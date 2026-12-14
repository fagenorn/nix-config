# The platform package (ADR-system-005): the agent_tools package (python/) in one
# interpreter environment with a build-time import of every module, one isolated
# launcher per command-table row, the standards directory and the platform
# manifest. `commands` is still the one command-to-module authority (#175 D4, D11;
# parent D2, D10, D13):
# `agent_tools.delivery.engine_commands.PLATFORM_MODULES` mirrors the rows of the commands an
# engine procedure may run, and tests/test_engine_commands.py pins the mirror to these rows.
# The revision record is the flake revision a project's lock pins (adoption's lock entry).
# The package links the .NET solution's agent-tools executable at libexec/agent-platform/agent-tools, on no
# PATH. A row whose value is "dotnet" (today forge-issue, forge-claim and owner-actions) is a launcher that execs it with the
# row's name as its subcommand (ADR-system-007); lib/agent-platform-check.nix pins the link and that its `commands` lists
# every such row.
{
  pkgs,
  revision,
  agentToolsDotnet,
}:
let
  inherit (pkgs) lib;
  python = pkgs.python3;
  source = ../python;
  sourceRoot = toString source;
  project = (lib.importTOML (source + "/pyproject.toml")).project;

  # Every .py file under agent_tools as a dotted module name; an __init__.py
  # names its package. Walking the tree means a new module is import-checked
  # without anyone editing a list.
  moduleOf =
    file:
    lib.removeSuffix ".__init__" (
      lib.replaceStrings [ "/" ] [ "." ] (lib.removeSuffix ".py" (lib.removePrefix "${sourceRoot}/" file))
    );
  modules = map moduleOf (
    lib.filter (lib.hasSuffix ".py") (
      map toString (lib.filesystem.listFilesRecursive (source + "/agent_tools"))
    )
  );

  pythonPackage = python.pkgs.buildPythonPackage {
    pname = project.name;
    inherit (project) version;
    pyproject = true;
    src = source;
    build-system = [ python.pkgs.setuptools ];
    pythonImportsCheck = modules;
  };

  env = python.withPackages (_: [ pythonPackage ]);

  # The package's pinned external tools, one output holding only /bin. It is not linked into $out/bin, so the
  # package puts no tool on a user's PATH.
  tools = pkgs.buildEnv {
    name = "agent-platform-tools";
    paths = [
      pkgs.ruff
      pkgs.nodejs
      pkgs.eslint
    ];
    pathsToLink = [ "/bin" ];
  };

  # The .NET SDK the dotnet-format lint member runs. It is in no launcher's closure (the launchers export
  # only `tools`), so the platform package stays free of the SDK; the lint builds it by this passthru.
  # It is the same prebuilt SDK the .NET package builds with. A runner gives `dotnet test` a PATH of this
  # directory alone, and the SDK's own build steps run `sh` (on macOS the app host signing step, through
  # MSBuild's Exec task), so the directory also holds the shell and the basic commands those steps call.
  dotnetTools = pkgs.buildEnv {
    name = "agent-platform-dotnet-tools";
    paths = [
      pkgs.dotnetCorePackages.sdk_10_0-bin
      pkgs.bash
      pkgs.coreutils
    ];
    pathsToLink = [ "/bin" ];
  };

  # A row maps a command to its module path under agent_tools, and the module is named for the command:
  # its last segment is the command with each "-" replaced by "_". A row whose value is "dotnet" instead
  # names a subcommand of the .NET agent-tools executable the package links (dotnetRow).
  # context-map-lint is a stable path other projects' CIs call without vendoring it (parent D15).
  commands = {
    "adopt-project" = "project_contract.adopt_project";
    "adr-number" = "delivery.adr_number";
    "agent-model-matrix" = "agent_model_matrix";
    "artifact-budget" = "delivery.artifact_budget";
    "attempt-budget" = "delivery.attempt_budget";
    "bypass-proof" = "console.bypass_proof";
    "cache-proxy" = "hosts.cache_proxy";
    "cleanup-issue" = "delivery.cleanup_issue";
    "closing" = "delivery.closing";
    "comment-lint" = "delivery.comment_lint";
    "conformance" = "project_contract.conformance";
    "console" = "console.console";
    "context-map-lint" = "delivery.context_map_lint";
    "copied-test-lint" = "delivery.copied_test_lint";
    "cut-sweep-issue" = "delivery.cut_sweep_issue";
    "diff-scope" = "delivery.diff_scope";
    "engine" = "delivery.engine";
    "fail-proof" = "delivery.fail_proof";
    "fallback-audit" = "project_contract.fallback_audit";
    "fleet-preflight" = "project_contract.fleet_preflight";
    "folder-trust" = "console.folder_trust";
    "forge-claim" = "dotnet";
    "forge-issue" = "dotnet";
    "grounded-facts" = "delivery.grounded_facts";
    "guard-policy" = "guard.guard_policy";
    "host-readiness" = "project_contract.host_readiness";
    "independent-review" = "delivery.independent_review";
    "instruction-surface-lint" = "delivery.instruction_surface_lint";
    "issue-branch" = "delivery.issue_branch";
    "issue-setup" = "delivery.issue_setup";
    "landing" = "delivery.landing";
    "lint-time" = "delivery.lint_time";
    "look-approval" = "delivery.look_approval";
    "look-lint" = "delivery.look_lint";
    "look-shoot" = "delivery.look_shoot";
    "mechanical-fix" = "delivery.mechanical_fix";
    "memory-floor" = "hosts.memory_floor";
    "node-lint" = "delivery.node_lint";
    "omlx-memory-watch" = "hosts.omlx_memory_watch";
    "owner-actions" = "dotnet";
    "plan-amend" = "delivery.plan_amend";
    "program-copies" = "delivery.program_copies";
    "pr-green" = "verification.pr_green";
    "proof-run" = "delivery.proof_run";
    "promotion" = "delivery.promotion";
    "release" = "release.release";
    "release-card" = "console.release_card";
    "resolve-project" = "project_contract.resolve_project";
    "router" = "delivery.router";
    "ruff-lint" = "delivery.ruff_lint";
    "run-retire" = "delivery.run_retire";
    "size-lint" = "delivery.size_lint";
    "skill-lint" = "skill_lint";
    "skipped-test-lint" = "delivery.skipped_test_lint";
    "sprint" = "console.sprint";
    "standards-lint" = "delivery.standards_lint";
    "suite-upkeep" = "delivery.suite_upkeep";
    "trial-report" = "delivery.trial_report";
    "verified-tree" = "verification.verified_tree";
    "verify-pending" = "verification.verify_pending";
    "verify-rounds" = "delivery.verify_rounds";
    "verify-slot" = "delivery.verify_slot";
  };

  dotnetRow = "dotnet";
  pythonCommands = lib.filterAttrs (_: path: path != dotnetRow) commands;
  dotnetCommands = lib.attrNames (lib.filterAttrs (_: path: path == dotnetRow) commands);

  # -I drops every PYTHON* variable, the working directory and the user site.
  # nixpkgs' sitecustomize still reads the NIX_PYTHON* variables under -I, and
  # this environment's python3 sets none of them, so the launcher clears them.
  # The shebang is bash under `-p`, which ignores BASH_ENV and the functions an
  # environment exports, so neither can run in place of the launcher's lines
  # (issue 377, where the lifecycle guard's row check execs the guard-policy
  # launcher). The root export points resolve-project at the package's own
  # manifest, so no home configuration is read (#1439). The tools export names the directory of the package's
  # pinned external tools, which a command runs by name on a PATH that is that directory alone; the pinned Ruff
  # is not linked into $out/bin, so the package's bin still holds only launchers.
  # A row whose module does not exist fails evaluation rather than building a
  # launcher that can only fail at run time (D14).
  checkedModule =
    name: path:
    let
      module = "agent_tools.${path}";
    in
    assert lib.assertMsg (lib.elem module modules)
      "agent-tools: command ${name} has no module ${module}";
    assert lib.assertMsg (
      lib.last (lib.splitString "." path) == lib.replaceStrings [ "-" ] [ "_" ] name
    ) "agent-tools: command ${name} runs ${module}, which is not named for it";
    module;

  writeLauncher =
    name: path:
    let
      module = checkedModule name path;
    in
    ''
      cat > "$out/bin/${name}" <<EOF
      #!${pkgs.runtimeShell} -p
      unset NIX_PYTHONPATH NIX_PYTHONPREFIX NIX_PYTHONEXECUTABLE
      export AGENT_PLATFORM_ROOT=$out/share/agent-platform
      export AGENT_PLATFORM_TOOLS=${tools}/bin
      exec ${env}/bin/python3 -I -m ${module} "\$@"
      EOF
      chmod 0555 "$out/bin/${name}"
      ${pkgs.stdenv.shellDryRun} "$out/bin/${name}"
    '';

  # A "dotnet" row's launcher. The runtime loads code named by any inherited DOTNET_*, COMPlus_* or CORECLR_*
  # variable (DOTNET_STARTUP_HOOKS, CORECLR_PROFILER_PATH and the like), so the launcher unsets each one by prefix
  # (bash's ${!prefix@}, the Nix bash having no compgen; the runtime reads these exact spellings) and mutes diagnostics.
  # The linked executable is a makeWrapper bash script that would read an inherited BASH_ENV and BASH_FUNC_* functions,
  # so the launcher runs it as `bash -p -e <script>`, which reads neither.
  writeDotnetLauncher = name: ''
    cat > "$out/bin/${name}" <<EOF
    #!${pkgs.runtimeShell} -p
    unset \''${!DOTNET_@} \''${!COMPlus_@} \''${!CORECLR_@}
    export DOTNET_EnableDiagnostics=0
    export AGENT_PLATFORM_ROOT=$out/share/agent-platform
    exec ${pkgs.runtimeShell} -p -e $out/libexec/agent-platform/agent-tools ${name} "\$@"
    EOF
    chmod 0555 "$out/bin/${name}"
    ${pkgs.stdenv.shellDryRun} "$out/bin/${name}"
  '';

  revisionRecord = pkgs.writeText "platform-revision.json" (
    builtins.toJSON (
      {
        schema_version = 1;
        type = "github";
      }
      // revision
    )
  );

  package =
    pkgs.runCommand "agent-platform"
      {
        passthru = {
          launchers = lib.mapAttrs (name: _: "${package}/bin/${name}") commands;
          inherit python tools dotnetCommands;
          dotnet-tools = dotnetTools;
          agent-tools-dotnet = agentToolsDotnet;
        };
      }
      ''
        mkdir -p "$out/bin" "$out/share/agent-platform" "$out/libexec/agent-platform"
        ln -s ${agentToolsDotnet}/bin/agent-tools "$out/libexec/agent-platform/agent-tools"
        cp ${../home/common/agent-skills/platform-manifest.json} "$out/share/agent-platform/platform-manifest.json"
        cp ${revisionRecord} "$out/share/agent-platform/platform-revision.json"
        cp -R ${../home/common/agent-skills/standards} "$out/share/agent-platform/standards"
        chmod -R u+w "$out/share/agent-platform"
        ${lib.concatStrings (lib.mapAttrsToList writeLauncher pythonCommands)}
        ${lib.concatStrings (map writeDotnetLauncher dotnetCommands)}
      '';
in
package
