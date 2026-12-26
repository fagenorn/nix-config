# Build the system config and switch to it when running `just` with no args
default: switch

hostname := `hostname | cut -d "." -f 1`

### macos
# Build the nix-darwin system configuration without switching to it
[macos]
build target_host=hostname flags="":
  @echo "Building nix-darwin config..." >&2
  {{build_slot}} nix --extra-experimental-features 'nix-command flakes'  build ".#darwinConfigurations.{{target_host}}.system" {{flags}}

# Fast Tier-1 Nix evaluation for the current macOS host without a full build
[macos]
nix-eval-fast target_host=hostname:
  @echo "Evaluating nix-darwin config for {{target_host}}..." >&2
  nix --extra-experimental-features 'nix-command flakes' eval --raw ".#darwinConfigurations.{{target_host}}.system.drvPath" >/dev/null

# Build the nix-darwin config with the --show-trace flag set
[macos]
trace target_host=hostname: (build target_host "--show-trace")

# Build the nix-darwin configuration and switch to it
# Fleet preflight (issue 1451) runs between the build and the activation, as a body line so --no-deps cannot skip it.
# It reads the working directory's tree (the one built and activated), not the justfile's, so --working-directory cannot split them.
[macos]
switch target_host=hostname: (build target_host)
  @echo "switching to new config for {{target_host}}"
  PYTHONPATH="$PWD/python" nix --extra-experimental-features 'nix-command flakes' shell --inputs-from "$PWD" nixpkgs#python3 --command python3 -B -m agent_tools.project_contract.fleet_preflight --manifest "$PWD/home/common/agent-skills/platform-manifest.json"
  sudo ./result/sw/bin/darwin-rebuild switch --flake ".#{{target_host}}"

# Mint a one-hour registration token per self-hosted runner (see
# hosts/common/darwin-github-runners.nix) for the repository its URL names, and
# install it into that runner's own token file, readable only by the runner's group;
# the runner daemon watches the file and registers on change. Needed once, after the
# first switch, or again after deleting /var/lib/github-runners/<name>/.runner.
# Naming another host mints here and installs there over ssh, which needs passwordless
# sudo on that host.
[macos]
register-runners target_host=hostname:
  #!/usr/bin/env bash
  set -euo pipefail
  triples=$(nix eval --raw ".#darwinConfigurations.{{target_host}}.config.services.github-runners" \
    --apply 'rs: builtins.concatStringsSep " " (map (r: "${builtins.replaceStrings [ "https://github.com/" ] [ "" ] r.url}=${r.tokenFile}=${if r.group == null then "_github-runner" else r.group}") (builtins.attrValues rs))')
  # install refuses a pipe as its source, so stage each token in a private file.
  umask 077
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT
  for triple in $triples; do
    slug=${triple%%=*}
    rest=${triple#*=}
    file=${rest%%=*}
    group=${rest#*=}
    echo "registering runner for $slug on {{target_host}}" >&2
    gh api -X POST "repos/$slug/actions/runners/registration-token" -q .token | tr -d '\n' > "$tmp"
    if [ "{{target_host}}" = "{{hostname}}" ]; then
      sudo install -m 0440 -o root -g "$group" "$tmp" "$file"
    else
      # The token travels on ssh's stdin into a private file on the target, never on a command line.
      ssh -o BatchMode=yes "{{target_host}}" "umask 077; t=\$(mktemp) && cat > \"\$t\" && sudo -n install -m 0440 -o root -g '$group' \"\$t\" '$file'; rc=\$?; rm -f \"\$t\"; exit \$rc" < "$tmp"
    fi
  done

### linux
# Build the NixOS configuration without switching to it
[linux]
build target_host=hostname flags="":
  @echo "Building NixOS config for {{target_host}}..." >&2
  {{build_slot}} nixos-rebuild build --flake .#{{target_host}} {{flags}}

# Fast Tier-1 Nix evaluation for the current Linux host without a full build
[linux]
nix-eval-fast target_host=hostname:
  @echo "Evaluating NixOS config for {{target_host}}..." >&2
  nix --extra-experimental-features 'nix-command flakes' eval --raw ".#nixosConfigurations.{{target_host}}.config.system.build.toplevel.drvPath" >/dev/null

# Build the NixOS config with the --show-trace flag set
[linux]
trace target_host=hostname: (build target_host "--show-trace")

# Build the NixOS configuration and switch to it.
# Fleet preflight (issue 1451) runs between the build and the activation, as a body line so --no-deps cannot skip it.
# It reads the working directory's tree (the one built and activated), not the justfile's, so --working-directory cannot split them.
[linux]
switch target_host=hostname: (build target_host)
  @echo "Switching NixOS config for {{target_host}}..."
  PYTHONPATH="$PWD/python" nix --extra-experimental-features 'nix-command flakes' shell --inputs-from "$PWD" nixpkgs#python3 --command python3 -B -m agent_tools.project_contract.fleet_preflight --manifest "$PWD/home/common/agent-skills/platform-manifest.json"
  sudo nixos-rebuild switch --flake .#{{target_host}}

## colmena
cbuild:
  colmena build

capply:
  colmena apply

# Update flake inputs to their latest revisions
update:
  nix flake update

## agent skills
# Run one skill eval. Pipeline evals sandbox the fixture repo and grade the artifacts;
# plan-only evals print the prompt + expected output for manual grading.
# See home/common/agent-skills/evals/README.md
evals skill id:
  ./home/common/agent-skills/evals/run-eval.sh {{skill}} {{id}}

# The source package the agent recipes run (#175 D6).
agent_tools_path := justfile_directory() / "python"
system_result := justfile_directory() / "result"

# The command that prints the saved ./result build's `agent-tools` executable (`agent-tools-dotnet-path`), quoted for a shell.
dotnet_lookup := quote(just_executable()) + ' --justfile ' + quote(justfile()) + ' agent-tools-dotnet-path'

# The command that builds this tree's agent-tools-dotnet package (a cached store path when unchanged) and prints its `agent-tools` executable (`agent-tools-dotnet-build`), quoted for a shell.
dotnet_build := quote(just_executable()) + ' --justfile ' + quote(justfile()) + ' agent-tools-dotnet-build'

# Shell text that gives the suite runner AGENT_TOOLS_DOTNET: a value already set is kept, else the saved ./result build's
# (`dotnet_lookup`), and with no saved build the variable stays unset (a CI shard has none). A failed lookup stops the recipe.
# `test-touched` does not use it: it runs no on-dotnet member (`Agent Workflow Tests .NET` does).
dotnet_env := 'if [ -z "${AGENT_TOOLS_DOTNET:-}" ]; then AGENT_TOOLS_DOTNET="$(' + dotnet_lookup + ')" || exit 1; fi; if [ -n "$AGENT_TOOLS_DOTNET" ]; then export AGENT_TOOLS_DOTNET; else unset AGENT_TOOLS_DOTNET; fi'

# The `SUITE_RUNNER_MEMBER_ENV` value of `test-files` up to its command: the runner gives the members it finally
# selects that match `tests/test_*_on_dotnet.py`, and no other, the `agent-tools` the command prints, when
# `dotnet_env` found none. A command that fails skips those members (`suite_member_env`).
dotnet_member_env := 'tests/test_*_on_dotnet.py=AGENT_TOOLS_DOTNET='

# The command that runs what follows it in one of this host's build slots, from the source tree
# (`agent_tools.hosts.build_slot_run`, ADR-delivery-042): it waits at most 600 s for a slot, then prints its no-slot line and
# exits 75 with nothing run (ADR-delivery-014 D9, ADR-delivery-022; the caller runs the identical call again). A slot the
# caller already holds (an engine heavy step's) is used and none is taken; a host that declares no build slots has no bound.
# A host with no `python3` on PATH (a fresh one, before its first activation) runs the command with no slot, so `just switch`
# can still bootstrap it: only `build`, `trace` and `switch` can run there, the other wrapped recipes need `python3` anyway.
build_slot := 'sh -c ' + quote('if command -v python3 >/dev/null 2>&1; then PYTHONPATH="$0" exec python3 -m agent_tools.hosts.build_slot_run run --wait-limit 600 -- "$@"; fi; exec "$@"') + ' ' + quote(agent_tools_path)

# Run the lints (verification command `lint`): every member runs and each failing one is named.
lint:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.verification_command lint

# Prepare for `lint` (the `prepare` of `just lint` that the host declaration is to carry): build the .NET SDK link the dotnet-format member reads, in a build slot taken only on a miss (`agent_tools.delivery.dotnet_format_lint --prepare`). It takes no slot of its own.
lint-tools:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.dotnet_format_lint --root {{quote(justfile_directory())}} --prepare

# Run the build then the agent workflow suite (verification command `test`), naming each failing member.
test:
  {{build_slot}} python3 -m agent_tools.delivery.verification_command test

# Run the named test files, classes (`file.py::Class`) and methods (`file.py::Class.method`) in parallel through the suite runner and name each failed file (the `test-files` command); `--changed-since REF` first adds the test cases the working tree changed since REF (a method, a class, or a whole file with its reason printed on a `suite-runner: whole` line); the runner's own default sets the parallelism. It runs its whole body in one of the host's build slots and then inside one of its verify slots (ADR-delivery-042), and there are two bounded waits, the build slot and then the verify slot, of at most 600 s each (ADR-delivery-014 D9): when none comes free it exits 75 with that slot's no-slot line and nothing ran, and the caller runs the identical call again (same files, same order, same directory), which takes back the verify queue's reserved place (ADR-delivery-022). The recipe does not retry.
[positional-arguments]
test-files +files:
  {{build_slot}} {{quote(just_executable())}} --justfile {{quote(justfile())}} --working-directory "$PWD" _test-files "$@"

# The body of `test-files`, which runs it in a build slot (the private recipe takes none of its own).
[positional-arguments]
_test-files +files:
  {{dotnet_env}}; tools="$(nix build --no-link --print-out-paths '{{justfile_directory()}}#agent-platform.tools')" && test -n "$tools" || exit 1; member_cmd={{quote(dotnet_build)}}; platform="$(nix build --no-link --print-out-paths '{{justfile_directory()}}#agent-platform')"; if [ -z "$platform" ]; then if {{dotnet_build}} >/dev/null; then exit 1; fi; echo "test-files: the .NET build failed, so the platform package did not build: the verify slot comes from the source tree" >&2; member_cmd=false; fi; slot() { if [ -n "$platform" ]; then "$platform/bin/verify-slot" "$@"; else python3 -m agent_tools.delivery.verify_slot "$@"; fi; }; export AGENT_PLATFORM_TOOLS="$tools/bin" WORKFLOW_POLICY_SURFACE=source PYTHONPATH="{{agent_tools_path}}" SUITE_RUNNER_MEMBER_ENV="{{dotnet_member_env}}$member_cmd"; slot run --wait-limit 600 -- python3 -m agent_tools.delivery.suite_runner "$@"

# The nix-config adapter of the fail proof (`fail-proof prove`, issue 2139): run each test case of the test files named after BASE, the base sha the engine passes, that changed since BASE (every case of a new file) as a member of its own, and write each case's name, verdict and seconds to `.test-proof/results.json` (gitignored; each run replaces it) in the common results form. The row of each case the change neither adds nor edits carries "untouched": true, so only an added or edited case that passes without the change stops the run (ADR-delivery-039). The engine runs it in its throwaway checkout, first with the change and then with the change's non-test part removed on a second, clean checkout, and names the same test paths both times: only those paths are read (`--proof-base`), so no other changed path and no suite judge adds a member and both runs select the same cases. A file that gains only module-level names (an import alias, a constant, a helper class) is measured as its added or edited cases plus the tests that reach an added name, not whole (ADR-delivery-039); any other module-level change keeps the whole file. It calls the suite runner straight from this tree's python, builds nothing from the checkout's flake, and takes no verify slot (a slot comes from a platform build of that flake). It runs in a build slot (ADR-delivery-042), inherited under fail-proof, which holds one, so it takes no second. `AGENT_PLATFORM_TOOLS`, when the engine's environment has it, reaches the tests through the contract's `env` entry. A selected `tests/test_*_on_dotnet.py` case gets the `agent-tools` of this checkout's own `agent-tools-dotnet` build, as `test-files` gives it (`dotnet_member_env`; the checkout has no saved `./result`, and each of the two checkouts builds its own); when that build fails the runner skips those cases and writes each as a row with `"ran": false` and the reason naming `AGENT_TOOLS_DOTNET`, which the proof records as not measured, never failing (issue 2526).
[positional-arguments]
test-proof base +files:
  base="$1"; shift; member_cmd={{quote(dotnet_build)}}; SUITE_RUNNER_MEMBER_ENV="{{dotnet_member_env}}$member_cmd" WORKFLOW_POLICY_SURFACE=source {{build_slot}} python3 -m agent_tools.delivery.suite_runner --proof-base "$base" --results .test-proof/results.json -- "$@"

# Fast Two-Tier TIA: workbench/** -> swarm-test, Nix modules -> nix-eval-fast, python/dotnet -> affected tests; escalate to full build + suite only on flake/shared core changes.
test-touched:
  {{build_slot}} sh -c 'dir="$1"; path="$2"; shift 2; tools="$(nix build --no-link --print-out-paths "$dir#agent-platform.tools")" && test -n "$tools" && AGENT_PLATFORM_TOOLS="$tools/bin" WORKFLOW_POLICY_SURFACE=source PYTHONPATH="$path" python3 -m agent_tools.delivery.touched_tests "$@"' sh {{quote(justfile_directory())}} {{quote(agent_tools_path)}} --base origin/main --recipes justfile --rows lib/agent-tools.nix --source-root python --pair home/common/claude-code/lifecycle_guard.py=tests/test_claude_permission_guard.py --cover-table python/agent_tools/delivery/step_covers.json --new-test-judges python/agent_tools/delivery/new_test_judges.json --cover 'python/agent_tools/delivery/step_covers.json=tests/test_touched_tests.py' --cover 'tests/test_engine_*.py=tests/test_step_coverage_judged.py' --cover 'tests/engine_*.py=tests/test_step_coverage_judged.py' --cover 'python/agent_tools/delivery/procedures/*=tests/test_step_coverage_judged.py' --cover 'tests/engine_stubbed_scenario.py=tests/test_stubbed_run_guard.py' --cover 'tests/dotnet_solution_copy.py=tests/test_dotnet_solution_copy.py' --results .test-proof/results.json --command-when 'workbench/**=just swarm-test' --eval-command 'just nix-eval-fast' --eval-when '*.nix' --eval-when 'data/*' --eval-when 'homebrew/*' --eval-when 'patches/*' --eval-when 'secrets/*' --eval-when 'vars/*' --build-command 'just build' --build-when flake.nix --build-when flake.lock --build-when .sops.yaml --build-when lib/helpers.nix --env-from 'tests/test_claude_permission_guard.py=just claude-guard-test-env' --member-env 'tests/test_*_on_dotnet.py=AGENT_TOOLS_DOTNET=just agent-tools-dotnet-path' --dotnet-tests

# Prepare for `conformance` (the `prepare` of `just conformance` that the host declaration is to carry): build the agent platform in a build slot when its out path is missing, and nothing when it exists. A failed evaluation or build exits with that program's own code.
conformance-tools:
  out="$(nix eval --raw {{quote(justfile_directory() + "#agent-platform.outPath")}})" || exit; if [ -e "$out" ]; then exit 0; fi; {{build_slot}} nix build --no-link {{quote(justfile_directory() + "#agent-platform")}}

# Run Conformance over every rule as the required CI check does (the conformance command). It takes no build slot: the host declares it a short command (ADR-delivery-024, ADR-delivery-042), and its bound would end it while it waited for one. Its tools are to be built by `conformance-tools` before its bound once the host declaration names it as the prepare. The platform is realised first, in the bound, and the realisation is noted as a build in the doing log (`agent_tools.delivery.bound_doing build`), so a stop in it names the build; the built `conformance` then runs with its `bin` first on PATH, as `nix shell` did.
conformance:
  out="$(PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.bound_doing build {{quote(justfile_directory() + "#agent-platform")}} -- nix build --no-link --print-out-paths {{quote(justfile_directory() + "#agent-platform")}})" || exit; test -n "$out" || { echo "conformance: the agent platform build printed no out path" >&2; exit 1; }; PATH="$out/bin:$PATH" exec conformance run --purpose ci --lint-times

# Print the two variables the lifecycle guard's test reads, from the built ./result (`test-touched` builds first).
claude-guard-test-env:
  @set -- $(nix-store --query --requisites ./result \
    | grep -- '-claude-code-settings\.json$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one generated Claude settings artifact; found $#" >&2; \
      exit 1; \
    fi; \
    settings="$1"; \
    set -- $(nix-store --query --requisites ./result \
      | grep -- '-claude-bash-lifecycle-guard-base-policy\.json$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one built guard base policy; found $#" >&2; \
      exit 1; \
    fi; \
    printf 'CLAUDE_SETTINGS_PATH=%s\nCLAUDE_GUARD_BASE_POLICY_PATH=%s\n' "$settings" "$1"

# The suite's members are found by pattern from the tree: every tests/test_*.py and home/common/agent-skills/tests/test_*.py, plus the one shell member, so a new test file needs no line here.
# A `!` entry is a real exception, one place for all of them: the files that need a built system (agent-installed-skill-tests runs most of them, test-touched runs the guard's test with the built settings, lib/omlx-check.nix runs the oMLX one) and the nightly ones (engine-cut-sweep, dotnet-analyzer-probe).
# Verify durable workflow lifecycle and skill contracts, the host declaration's suite_jobs, else min(8, CPUs - 2), test files at a time, longest first (SUITE_RUNNER_JOBS or --jobs N sets the cap; --jobs 1 runs them serially with live output). The suite gets the platform package's pinned tools.
agent-workflow-tests *args:
  {{dotnet_env}}; {{build_slot}} sh -c 'dir="$1"; path="$2"; shift 2; tools="$(nix build --no-link --print-out-paths "$dir#agent-platform.tools")" && test -n "$tools" && AGENT_PLATFORM_TOOLS="$tools/bin" PYTHONPATH="$path" python3 -m agent_tools.delivery.suite_runner "$@"' sh {{quote(justfile_directory())}} {{quote(agent_tools_path)}} {{args}} \
    'tests/test_*.py' \
    'home/common/agent-skills/tests/test_*.py' \
    'workbench/tests/test_*.py' \
    home/common/agent-skills/evals/tests/test-run-eval-tree.sh \
    '!tests/test_agent_tools_launchers.py' \
    '!tests/test_claude_code_installed.py' \
    '!tests/test_claude_permission_guard.py' \
    '!tests/test_claude_permission_guard_own_files.py' \
    '!tests/test_impeccable_installed.py' \
    '!tests/test_promotion_installed.py' \
    '!tests/test_omlx_configure.py' \
    '!tests/test_engine_cut_sweep_daily.py' \
    '!tests/test_dotnet_analyzer_policy.py' \
    '!tests/test_proof_run_on_dotnet.py' \
    '!tests/test_proof_run_units.py' \
    '!tests/test_proof_watch.py' \
    '!tests/test_proof_watch_card_on_dotnet.py' \
    '!tests/test_test_upkeep.py' \
    '!tests/test_test_upkeep_schedule.py' \
    '!tests/test_cache_proxy.py' \
    '!tests/test_cache_keepalive.py' \
    '!tests/test_console_action_command_lines.py' \
    '!tests/test_console_control_shots.py' \
    '!tests/test_console_controls.py' \
    '!tests/test_console_goal_box.py' \
    '!tests/test_console_home_guest_door.py' \
    '!tests/test_console_home_page.py' \
    '!tests/test_console_issue_link_touch.py' \
    '!tests/test_console_look_screenshots.py' \
    '!tests/test_console_page.py' \
    '!tests/test_console_page_phone_lanes.py' \
    '!tests/test_console_page_refused_refresh.py' \
    '!tests/test_console_screenshot_clock.py' \
    '!tests/test_console_screenshot_desk_moments.py' \
    '!tests/test_console_screenshots.py' \
    '!tests/test_console_screenshots_desk_lanes.py' \
    '!tests/test_console_screenshots_desk_rows.py'

# Quarantined tests for disabled legacy daemons (proof-run, suite-upkeep, claude-cache-proxy; nightly/manual only)
legacy-daemon-tests *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.suite_runner {{args}} \
    tests/test_proof_run_on_dotnet.py \
    tests/test_proof_run_units.py \
    tests/test_proof_watch.py \
    tests/test_proof_watch_card_on_dotnet.py \
    tests/test_test_upkeep.py \
    tests/test_test_upkeep_schedule.py \
    tests/test_cache_proxy.py \
    tests/test_cache_keepalive.py

# Quarantined retired Python console browser tests (nightly/manual only; Swarm UI replaces legacy console)
retired-console-browser-tests *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.suite_runner {{args}} \
    tests/test_console_action_command_lines.py \
    tests/test_console_control_shots.py \
    tests/test_console_controls.py \
    tests/test_console_goal_box.py \
    tests/test_console_home_guest_door.py \
    tests/test_console_home_page.py \
    tests/test_console_issue_link_touch.py \
    tests/test_console_look_screenshots.py \
    tests/test_console_page.py \
    tests/test_console_page_phone_lanes.py \
    tests/test_console_page_refused_refresh.py \
    tests/test_console_screenshot_clock.py \
    tests/test_console_screenshot_desk_moments.py \
    tests/test_console_screenshots.py \
    tests/test_console_screenshots_desk_lanes.py \
    tests/test_console_screenshots_desk_rows.py

# The suite's .NET-driven members, `tests/test_*_on_dotnet.py`: they are members of `agent-workflow-tests` by name, and CI's .NET check runs them here with the built executable in AGENT_TOOLS_DOTNET (a value already set is kept, else the saved build's). With no such file it prints one line and exits 0.
agent-workflow-tests-on-dotnet *args:
  set -- tests/test_*_on_dotnet.py; \
    if [ ! -e "$1" ]; then echo "no tests/test_*_on_dotnet.py member yet; nothing to run"; exit 0; fi; \
    {{dotnet_env}}; \
    if [ -z "${AGENT_TOOLS_DOTNET:-}" ]; then echo "AGENT_TOOLS_DOTNET is not set and there is no saved ./result build to take it from (run just build)" >&2; exit 1; fi; \
    tools="$(nix build --no-link --print-out-paths '{{justfile_directory()}}#agent-platform.tools')" && test -n "$tools" && AGENT_PLATFORM_TOOLS="$tools/bin" PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.suite_runner {{args}} 'tests/test_*_on_dotnet.py' '!tests/test_proof_run_on_dotnet.py' '!tests/test_proof_watch_card_on_dotnet.py'

# Print the `agent-tools` executable of the agent-tools-dotnet package in the saved ./result build (`just build` saves it; each build replaces it); nothing when there is no ./result. A failed query stops it.
agent-tools-dotnet-path:
  @if [ -e ./result ]; then \
    requisites="$(nix-store --query --requisites ./result)" || exit 1; \
    set -- $(printf '%s\n' "$requisites" | grep -E -- '-agent-tools-dotnet(-[0-9][^/]*)?$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one agent-tools-dotnet path in ./result; found $#" >&2; \
      exit 1; \
    fi; \
    printf '%s/bin/agent-tools\n' "$1"; \
  fi

# Build this tree's agent-tools-dotnet package and print its `agent-tools` executable. A failed build shows nix's error and exits non-zero.
agent-tools-dotnet-build:
  @out="$({{build_slot}} nix build --no-link --print-out-paths '{{justfile_directory()}}#agent-tools-dotnet')" && test -n "$out" && printf '%s/bin/agent-tools\n' "$out"

# Validate every explicit pipeline dispatch and print the representative trace.
agent-model-matrix:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.agent_model_matrix validate
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.agent_model_matrix trace representative

# Compare the instruction documents each agent profile loads at two revisions (#155 D9).
agent-instruction-load *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.instruction_load {{args}}

# Run this host's due read-only verification checks and close passing issues (issue 630)
verify host *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.verification.verify_pending run --host {{host}} {{args}}

# Shoot the console's sprint states against a fixture console, 206 PNGs into out (default ~/tmp/clarity-screenshots), the project view's four states, the reviewed project's sprint detail and the same detail with its Answer pressed at 1440 and 390 px (#2844, #2865, #2878; the real-projects capture, with --answer-sprint, is in the module docstring), then the four desk moments at 1440 and 390 px (#1086, #2303), then the desk rows, the opened row and the stopped runs at 390 px (#2270, #2357), then the desk lanes, the busy and idle sprints, the pause lanes, the working sprint beside a paused delivery and the thirteen-row Work list folded and opened at 1440 and 390 px (#2310, #2399, #2430, #2452, #2635), then the activation cards before and after the console closes the stale one at 1440 and 390 px (#2403), then the sprint whose manager is in a step with an unread message and the same sprint after the read at 1440 and 390 px (#2657), then the desk while the stream is broken and not up to date and the desk after it is back at 1440 and 390 px (#2697), then the guest's Home, his Home with a card he may answer, a scoped project's view and one sprint's page, each through the guest door at 1440 and 390 px (#2894), then the desk rows' fit the desk lanes' colours and the issue links' 44 px touch areas with a Chromium required.
console-screenshots out="":
  #!/usr/bin/env bash
  set -euo pipefail
  pkgs='(builtins.getFlake (toString ./.)).inputs.nixpkgs.legacyPackages.${builtins.currentSystem}'
  py=$(nix build --no-link --print-out-paths --impure --expr "($pkgs).python3.withPackages (ps: [ ps.playwright ])")
  browsers=$(nix build --no-link --print-out-paths --impure --expr "($pkgs).playwright-driver.browsers")
  dir="{{out}}"
  dir="${dir:-$HOME/tmp/clarity-screenshots}"
  code=0
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshots --out "$dir" || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshot_desk_moments --out "$dir" || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshots --out "$dir" --states desk-rows,desk-row-open,stopped-runs --widths 390 || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshots --out "$dir" --states desk-lanes,desk-busy-idle,desk-lane-pauses,desk-paused-delivery,desk-many-rows,desk-many-rows-open --widths 1440,390 || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshots --out "$dir" --states activation-cards-open,activation-cards --widths 1440,390 || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshots --out "$dir" --states manager-in-step,manager-step-read --widths 1440,390 || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshots --out "$dir" --states guest-page,guest-steer,guest-project,guest-sprint --widths 1440,390 || code=$?
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_screenshot_not_up_to_date --out "$dir" || code=$?
  CONSOLE_REQUIRE_CHROMIUM=1 PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m unittest tests.test_console_screenshots_desk_rows tests.test_console_screenshots_desk_lanes tests.test_console_issue_link_touch || code=$?
  exit "$code"

# Run each console browser test file in its own process with a Chromium required, retrying a file once after a playwright timeout or launch error, and write the tier report to `report` when given; file names after `report` run only those files, each once, and `report` is then an empty first argument (`just console-browser-tests '' tests/test_console_x.py`), never a test file: a `.py` report is refused (#2586, #2636).
[positional-arguments]
console-browser-tests report="" *files:
  #!/usr/bin/env bash
  set -euo pipefail
  pkgs='(builtins.getFlake (toString ./.)).inputs.nixpkgs.legacyPackages.${builtins.currentSystem}'
  py=$({{build_slot}} nix build --no-link --print-out-paths --impure --expr "($pkgs).python3.withPackages (ps: [ ps.playwright ])")
  browsers=$({{build_slot}} nix build --no-link --print-out-paths --impure --expr "($pkgs).playwright-driver.browsers")
  report="$1"
  args=(--root "{{justfile_directory()}}")
  if [ -n "$report" ]; then
    mkdir -p "$(dirname "$report")"
    args+=(--report "$report")
  fi
  files=("${@:2}")
  if [ "${#files[@]}" -gt 0 ]; then
    args+=(--files "${files[@]}")
  fi
  {{build_slot}} env PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m agent_tools.delivery.browser_tier run "${args[@]}"

# Shoot the states LOOK_STATES names at 1440 and 390 px into out, `<state>-<width>.png`, an unknown name adding none (#2708).
look-screenshots out=".look-screenshots":
  #!/usr/bin/env bash
  set -euo pipefail
  pkgs='(builtins.getFlake (toString ./.)).inputs.nixpkgs.legacyPackages.${builtins.currentSystem}'
  py=$({{build_slot}} nix build --no-link --print-out-paths --impure --expr "($pkgs).python3.withPackages (ps: [ ps.playwright ])")
  browsers=$({{build_slot}} nix build --no-link --print-out-paths --impure --expr "($pkgs).playwright-driver.browsers")
  PLAYWRIGHT_BROWSERS_PATH="$browsers" PYTHONPATH="{{agent_tools_path}}" "$py/bin/python3" -m tests.console_look_screenshots --out {{quote(out)}}

# Cut the stubbed delivery after each event and result file of its ledger and continue it (nightly, daily in CI).
engine-cut-sweep:
  tools="$(nix build --no-link --print-out-paths '{{justfile_directory()}}#agent-platform.tools')" && test -n "$tools" && AGENT_PLATFORM_TOOLS="$tools/bin" PYTHONPATH="{{agent_tools_path}}" python3 -m unittest -v tests/test_engine_cut_sweep_daily.py

# Build one probe project with a planted violation of each NET11 analyzer id and expect exactly those ids as the build's errors (nightly).
dotnet-analyzer-probe:
  PYTHONPATH="{{agent_tools_path}}" python3 -m unittest -v tests/test_dotnet_analyzer_policy.py

# Rewrite the committed records of the uninterrupted stubbed deliveries (the direct one and the outline one) that the cut sweeps compare against.
engine-cut-reference:
  tools="$(nix build --no-link --print-out-paths '{{justfile_directory()}}#agent-platform.tools')" && test -n "$tools" && AGENT_PLATFORM_TOOLS="$tools/bin" ENGINE_CUT_RECORD=write PYTHONPATH="{{agent_tools_path}}" python3 -m unittest -v tests/test_engine_cut_sweep_daily.py -k test_the_uninterrupted_run_matches_the_committed_record

# Check the skill contracts, agent-tool launchers, generated Claude settings and Claude launchers against what the Nix build installs.
agent-installed-skill-tests: build
  @set -- $(nix-store --query --requisites ./result \
    | grep -- '-home-manager-files$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one built home-manager-files output; found $#" >&2; \
      exit 1; \
    fi; \
    installed_home="$1"; \
    set -- $(nix-store --query --requisites ./result \
      | grep -- '-claude-code-settings\.json$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one generated Claude settings artifact; found $#" >&2; \
      exit 1; \
    fi; \
    settings="$1"; \
    set -- $(nix-store --query --requisites ./result \
      | grep -- '-claude-bash-lifecycle-guard-base-policy\.json$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one built guard base policy; found $#" >&2; \
      exit 1; \
    fi; \
    base_policy="$1"; \
    set -- $(nix-store --query --requisites ./result \
      | grep -- '-claude-code-with-accounts-[^/]*$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one built Claude Code package; found $#" >&2; \
      exit 1; \
    fi; \
    AGENT_SKILLS_INSTALLED_HOME="$installed_home" AGENT_TOOLS_SYSTEM_RESULT="{{system_result}}" CLAUDE_SETTINGS_PATH="$settings" CLAUDE_GUARD_BASE_POLICY_PATH="$base_policy" CLAUDE_CODE_PACKAGE="$1" python3 -m unittest -v \
      home/common/agent-skills/tests/test_dispatch_contracts.py \
      home/common/agent-skills/tests/test_shell_example_contracts.py \
      home/common/agent-skills/tests/test_workflow_skill_contracts.py \
      tests/test_agent_tools_launchers.py \
      tests/test_promotion_installed.py \
      tests/test_impeccable_installed.py \
      tests/test_claude_code_installed.py \
      tests/test_claude_permission_guard_own_files.py

# Compare the skills activated on this host (~/.claude/skills) with the skill source; run it after a switch, since `test` checks the skills from source only (issue 1580).
agent-activated-skill-tests:
  env -u WORKFLOW_POLICY_SURFACE PYTHONPATH="{{agent_tools_path}}" python3 -m unittest -v -k test_installed_policy_surface_matches_source_contract home/common/agent-skills/tests/test_workflow_skill_contracts.py

## claude code
# Print the Nix-generated ~/.claude/settings.json exactly as the next switch will write it.
show-claude-settings: build
  @set -- $(nix-store --query --requisites ./result \
    | grep -- '-claude-code-settings\.json$' || true); \
    if [ "$#" -ne 1 ]; then \
      echo "expected exactly one generated Claude settings artifact; found $#" >&2; \
      exit 1; \
    fi; \
    cat "$1"

## branch protection
# Idempotent: the API replaces the whole protection object, so re-running after a job
# rename converges. `main` is written literally in all three recipes on purpose —
# gh's {branch} placeholder expands to the *current* branch, which would point these
# at whatever branch you happen to be standing on.
#
# `just` shows only the LAST comment line of a block in `just --list`, so each recipe
# keeps its one-line summary immediately above it.

# Apply .github/branch-protection.json to `main`, making its contexts required checks.
protect-main:
  gh api --method PUT repos/{owner}/{repo}/branches/main/protection \
    --input .github/branch-protection.json

# Remove all branch protection from `main` — the documented undo for protect-main.
unprotect-main:
  gh api --method DELETE repos/{owner}/{repo}/branches/main/protection

# Note the API asymmetry when reading the output: GET returns enforce_admins as an object,
# {"enabled": true}, where PUT takes a plain boolean.

# Print `main`'s live branch protection as GitHub currently has it.
show-protection:
  gh api repos/{owner}/{repo}/branches/main/protection

## remote nix vm installation
install IP:
  ssh -o "StrictHostKeyChecking no" nixos@{{IP}} "sudo bash -c '\
    nix-shell -p git --run \"cd /root/ && \
    if [ -d \"nix-config\" ]; then \
        rm -rf nix-config; \
    fi && \
    git clone https://github.com/ironicbadger/nix-config.git && \
    cd nix-config/lib/install && \
    sh install-nix.sh\"'"


# Profile Workflow run dirs: fresh and cache-read tokens, wall time and tool calls per phase, agent, label family and delivered issue
agent-run-profile *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.run_profile {{args}}

# Apply issue #70's token-and-quality gate to a trials manifest of emitted cost records
agent-gate-bundle *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.agent_gate_bundle {{args}}

# Certify issue 554's forge pr_merge against the live sandbox repository (real GitHub calls)
release-merge-certification *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m tests.release_merge_certification {{args}}

# Capture, evaluate, validate and advance promotion candidates (#127)
[positional-arguments]
promotion *args:
  PYTHONPATH="{{agent_tools_path}}" python3 -m agent_tools.delivery.promotion "$@"

# Garbage collect old OS generations and remove stale packages from the nix store
gc generations="5":
  nix-env --delete-generations {{generations}}
  nix-store --gc

## swarm & agy
# Rebuild the Swarm React frontend static assets (`workbench/web/dist`)
swarm-build:
  cd workbench/web && npm install --no-audit --no-fund && npm run build

# Run Swarm unit and end-to-end tests
swarm-test:
  python3 -W default -m unittest discover -s workbench/tests -p 'test_*.py' -v

# Run Swarm locally from source on port 27184
swarm port="27184":
  python3 -m workbench --port {{port}}

# Aliases for backwards compatibility
workbench-build: swarm-build
workbench-test: swarm-test
workbench port="27184": (swarm port)

# Fetch the latest official Antigravity CLI (`agy`) release manifests for updating `lib/agy-cli.nix`
agy-update:
  @echo "=== darwin_arm64 ==="
  @curl -fsSL https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/darwin_arm64.json
  @echo ""
  @echo "=== linux_amd64 ==="
  @curl -fsSL https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json
  @echo ""
