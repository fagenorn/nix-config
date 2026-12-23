{
  inputs,
  pkgs,
  ...
}:
let
  agyPackage = inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.agy-cli;
  workbenchPackage = inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.workbench;
in
{
  # Declaratively install Google Antigravity CLI (`agy`) and Workbench (`workbench`)
  # on every managed host via Nix.
  home.packages = [
    agyPackage
    workbenchPackage
  ];
}
