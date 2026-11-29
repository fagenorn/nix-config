# Runs the platform package's own resolve-project with an empty HOME and checks that the
# package carries its standards and manifest byte for byte (#1439). A flake check only:
# flake.nix imports it under `checks`, so no host builds it.
{
  pkgs,
  platform,
  dotnet,
  standards,
  manifest,
}:
pkgs.runCommand "agent-platform-check"
  {
    # The platform package's requisites, the store paths its closure holds.
    exportReferencesGraph = [
      "platform-requisites"
      platform
    ];
    nativeBuildInputs = [
      pkgs.python3
      pkgs.diffutils
    ];
  }
  ''
    root=${platform}/share/agent-platform
    export HOME="$TMPDIR/empty-home"
    mkdir "$HOME"

    ${platform}/bin/resolve-project platform-status > "$TMPDIR/status.json"
    python3 - "$TMPDIR/status.json" "$root/platform-manifest.json" <<'PY'
    import json, sys
    status = json.load(open(sys.argv[1]))
    actual = status["platform"]["manifest_path"]
    if actual != sys.argv[2]:
        print(f"platform.manifest_path expected {sys.argv[2]} but was {actual}", file=sys.stderr)
        sys.exit(1)
    PY

    test -f "$root/standards/the-bar.md" || { echo "standards/the-bar.md is not a file" >&2; exit 1; }
    ls "$root"/standards/stacks/*.md > /dev/null || { echo "standards/stacks holds no *.md" >&2; exit 1; }
    diff -r ${standards} "$root/standards"
    cmp ${manifest} "$root/platform-manifest.json"

    # The check names the .NET package's path with its context discarded, so it compares the path
    # without building the package.
    # The platform package links the .NET executable, on no PATH, and every command-table row whose
    # value is "dotnet" is a subcommand it lists.
    # exe-begin
    # The executable is the intended package's own bin/agent-tools, not any executable that lists the commands: a
    # stale file at the path, or a link to another package, fails here even while the intended package is in the
    # closure through another path.
    exe=${platform}/libexec/agent-platform/agent-tools
    test -x "$exe" || { echo "libexec/agent-platform/agent-tools is not executable" >&2; exit 1; }
    test "$(readlink "$exe")" = ${builtins.unsafeDiscardStringContext "${dotnet}"}/bin/agent-tools || { echo "libexec/agent-platform/agent-tools is not a link to the agent-tools-dotnet package's bin/agent-tools" >&2; exit 1; }
    # exe-end
    test ! -e ${platform}/bin/agent-tools || { echo "bin/agent-tools exists: the .NET executable must stay off PATH" >&2; exit 1; }
    mkdir "$TMPDIR/dotnet-home"
    HOME="$TMPDIR/dotnet-home" DOTNET_CLI_TELEMETRY_OPTOUT=1 "$exe" commands > "$TMPDIR/commands.txt"
    for row in ${pkgs.lib.escapeShellArgs platform.dotnetCommands}; do grep -qxF "$row" "$TMPDIR/commands.txt" || { echo "agent-tools commands does not list $row" >&2; exit 1; }; done
    # requisites-begin
    # The graph must hold the platform path itself, so a missing or unreadable graph file fails
    # here; only then does grep's status 0 (a line) show the .NET path is a requisite, status 1
    # (no line) that it is not, and any other status is a grep failure. The check names the .NET
    # package's path with its context discarded, so it compares the path without building it.
    requisites="$TMPDIR/platform-requisites"
    grep -qxF ${platform} "$requisites" || { echo "$requisites does not list the platform package" >&2; exit 1; }
    status=0
    grep -qxF ${builtins.unsafeDiscardStringContext "${dotnet}"} "$requisites" || status=$?
    case "$status" in
      0) ;;
      1) echo "agent-tools-dotnet is not a requisite of agent-platform" >&2; exit 1 ;;
      *) echo "grep failed with status $status reading $requisites" >&2; exit 1 ;;
    esac
    # requisites-end

    python3 - "$root/platform-revision.json" <<'PY'
    import json, re, sys
    record = json.load(open(sys.argv[1]))
    members = {"schema_version", "type", "owner", "repo", "rev", "narHash", "lastModified"}
    problems = []
    if set(record) != members:
        problems.append(f"members are {sorted(record)}")
    if record.get("type") != "github":
        problems.append("type is not github")
    if record.get("owner") != "fagenorn":
        problems.append("owner is not fagenorn")
    if record.get("repo") != "nix-config":
        problems.append("repo is not nix-config")
    rev = record.get("rev")
    if rev is not None and not (isinstance(rev, str) and re.fullmatch(r"[0-9a-f]{40}", rev)):
        problems.append("rev is neither null nor 40 lower-case hex")
    nar = record.get("narHash")
    if not (isinstance(nar, str) and nar.startswith("sha256-")):
        problems.append("narHash does not start with sha256-")
    if problems:
        print("platform-revision.json: " + "; ".join(problems), file=sys.stderr)
        sys.exit(1)
    PY

    if [ -n "$(ls -A "$HOME")" ]; then
      echo "HOME is no longer empty: $(ls -A "$HOME")" >&2
      exit 1
    fi
    touch "$out"
  ''
