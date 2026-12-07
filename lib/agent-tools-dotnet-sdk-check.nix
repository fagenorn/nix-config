# Fails when the source-built .NET SDK (`dotnet-vmr`) is in the build closure of the .NET package, its
# tests check or the formatter's SDK. The check names each `.drv` without its outputs and reads the `.drv`
# files, so it builds none of them. A flake check only: flake.nix imports it under `checks`.
{
  pkgs,
  package,
  tests,
  dotnetTools,
}:
let
  # A plain `drvPath` would make the check build every derivation of the closure, the SDK included.
  packageDrv = builtins.unsafeDiscardOutputDependency package.drvPath;
  testsDrv = builtins.unsafeDiscardOutputDependency tests.drvPath;
  toolsDrv = builtins.unsafeDiscardOutputDependency dotnetTools.drvPath;
in
pkgs.runCommand "agent-tools-dotnet-prebuilt-sdk" { } ''
  # vmr-begin
  export LC_ALL=C
  if [ -z "$(printenv NIX_STORE || true)" ]; then
    echo "NIX_STORE is not set" >&2
    exit 1
  fi
  # Walks the input derivations of each .drv, the entries written as ("<drv>",[ in its list, from the root.
  lacks_vmr() {
    name=$1
    root=$2
    seen="$TMPDIR/seen-$name"
    frontier="$TMPDIR/frontier-$name"
    found="$TMPDIR/found-$name"
    level="$TMPDIR/level-$name"
    printf '%s\n' "$root" > "$seen"
    printf '%s\n' "$root" > "$frontier"
    while [ -s "$frontier" ]; do
      : > "$level"
      set --
      while IFS= read -r path; do
        if [ ! -f "$path" ] || [ ! -r "$path" ]; then
          echo "$path, a derivation $name reaches, is not readable" >&2
          exit 1
        fi
        set -- "$@" "$path"
        # A level can hold thousands of derivations: read them in batches under the argument limit.
        if [ "$#" -ge 200 ]; then
          cat "$@" >> "$level" || { echo "a derivation $name reaches is not readable" >&2; exit 1; }
          set --
        fi
      done < "$frontier"
      if [ "$#" -gt 0 ]; then
        cat "$@" >> "$level" || { echo "a derivation $name reaches is not readable" >&2; exit 1; }
      fi
      status=0
      grep -oE '\("'"$NIX_STORE"'/[0-9a-z]{32}-[^"/]*\.drv",\[' "$level" > "$found" || status=$?
      case "$status" in
        0 | 1) ;;
        *) echo "grep failed with status $status reading the derivations $name reaches" >&2; exit 1 ;;
      esac
      sed -e 's/^("//' -e 's/",\[$//' "$found" | sort -u > "$found.sorted"
      comm -13 "$seen" "$found.sorted" > "$frontier"
      cat "$seen" "$frontier" | sort -u > "$seen.next"
      mv "$seen.next" "$seen"
    done
    status=0
    grep -E "^$NIX_STORE/[0-9a-z]{32}-dotnet-vmr-" "$seen" > "$found" || status=$?
    case "$status" in
      0) echo "$name reaches dotnet-vmr, the source-built .NET SDK" >&2; cat "$found" >&2; exit 1 ;;
      1) ;;
      *) echo "grep failed with status $status reading the derivations $name reaches" >&2; exit 1 ;;
    esac
  }
  lacks_vmr agent-tools-dotnet ${packageDrv}
  lacks_vmr agent-tools-dotnet-tests ${testsDrv}
  lacks_vmr agent-platform.dotnet-tools ${toolsDrv}
  # vmr-end
  touch "$out"
''
