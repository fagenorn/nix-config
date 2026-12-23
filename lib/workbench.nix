# Pure Nix package for Workbench (model-agnostic, SQLite-first Agent Console).
# Bundles the Python server + built React static assets (`workbench/web/dist`).
# Rebuild static assets with `just workbench-build` after editing `workbench/web/src/`.
{
  pkgs,
}:
let
  python = pkgs.python3;
  src = pkgs.lib.cleanSourceWith {
    src = ../workbench;
    filter =
      path: type:
      let
        rel = pkgs.lib.removePrefix (toString ../workbench + "/") (toString path);
      in
      !(
        pkgs.lib.hasPrefix "web/node_modules" rel
        || pkgs.lib.hasSuffix ".pyc" rel
        || baseNameOf path == "__pycache__"
      );
  };
in
pkgs.stdenvNoCC.mkDerivation {
  pname = "workbench";
  version = "1.0.0";
  inherit src;

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    if [ ! -f web/dist/index.html ]; then
      echo "workbench: web/dist/index.html missing — run 'just workbench-build' first" >&2
      exit 1
    fi

    mkdir -p "$out/share/workbench/workbench" "$out/bin"
    cp -r __init__.py __main__.py server "$out/share/workbench/workbench/"
    mkdir -p "$out/share/workbench/workbench/web"
    cp -r web/dist "$out/share/workbench/workbench/web/"

    cat > "$out/bin/workbench" <<EOF
    #!${pkgs.bash}/bin/bash
    set -euo pipefail
    export PYTHONPATH="$out/share/workbench"
    exec ${python}/bin/python3 -m workbench --static-dir "$out/share/workbench/workbench/web/dist" "\$@"
    EOF
    chmod 0755 "$out/bin/workbench"
    ln -s workbench "$out/bin/swarm"
    runHook postInstall
  '';

  meta = with pkgs.lib; {
    description = "Swarm — model-agnostic, SQLite-first parallel agent console";
    mainProgram = "swarm";
  };
}
