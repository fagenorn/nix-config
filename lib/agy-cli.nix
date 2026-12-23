# Pure Nix package for Google Antigravity CLI (`agy`).
# Run `just agy-update` to check the latest upstream manifest and hashes.
{
  pkgs,
}:
let
  version = "1.6.2";
  buildId = "5702762789470208";

  sources = {
    aarch64-darwin = {
      url = "https://storage.googleapis.com/antigravity-public/antigravity-cli/${version}-${buildId}/darwin-arm/cli_mac_arm64.tar.gz";
      sha512 = "3acd4381990493ae9380b7870e76602c85d28abe00c6335b3b09be1aaf12dcbeb784ceddea4d2ad3c98f2a4b3c7eefccf0e880c9235a5aeec7b89ab643630ec0";
    };
    x86_64-linux = {
      url = "https://storage.googleapis.com/antigravity-public/antigravity-cli/${version}-${buildId}/linux-x64/cli_linux_x64.tar.gz";
      sha512 = "97ce6d696c04f8cc871a92097c043e0f9d092298963a7ec2af8d9b5f72d83dc2b62ebb067fbf2ab8d4d06bbabb91408504dbfd24f93f557fd39d40088cdae971";
    };
  };

  system = pkgs.stdenv.hostPlatform.system;
  info = sources.${system} or (throw "agy-cli: unsupported system ${system}");
in
pkgs.stdenvNoCC.mkDerivation {
  pname = "agy-cli";
  inherit version;

  src = pkgs.fetchurl {
    inherit (info) url sha512;
  };

  sourceRoot = ".";
  nativeBuildInputs = pkgs.lib.optionals pkgs.stdenv.isLinux [ pkgs.autoPatchelfHook ];
  buildInputs = pkgs.lib.optionals pkgs.stdenv.isLinux [ pkgs.stdenv.cc.cc.lib ];

  # Preserve Apple Mach-O code signature intact on macOS.
  dontFixup = pkgs.stdenv.isDarwin;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin"
    install -m 0755 antigravity "$out/bin/agy"
    ln -s agy "$out/bin/antigravity"
    runHook postInstall
  '';

  meta = with pkgs.lib; {
    description = "Google Antigravity CLI (agy)";
    homepage = "https://antigravity.google";
    platforms = [
      "aarch64-darwin"
      "x86_64-linux"
    ];
    mainProgram = "agy";
  };
}
