{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
    nixpkgs-unstable.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

    nixpkgs-darwin.url = "github:NixOS/nixpkgs/nixpkgs-25.11-darwin";
    nix-darwin.url = "github:lnl7/nix-darwin/nix-darwin-25.11";
    nix-darwin.inputs.nixpkgs.follows = "nixpkgs-darwin";

    nix-homebrew.url = "github:zhaofengli-wip/nix-homebrew";
    homebrew-core = {
      url = "github:homebrew/homebrew-core";
      flake = false;
    };
    homebrew-cask = {
      url = "github:homebrew/homebrew-cask";
      flake = false;
    };
    homebrew-bundle = {
      url = "github:homebrew/homebrew-bundle";
      flake = false;
    };

    # oMLX (MLX inference server) Homebrew tap: the formula lives in the project repo itself.
    # Advances with `just update`; the eleven-m5 host installs the formula.
    omlx-tap = {
      url = "github:jundot/omlx";
      flake = false;
    };

    # Splash (external Metal engine oMLX serves Qwen GGUFs through) Homebrew tap; the eleven-m5
    # host installs the formula.
    splash-tap = {
      url = "github:incoai/homebrew-tap";
      flake = false;
    };

    nikitabobko-tap = {
      url = "github:nikitabobko/homebrew-tap";
      flake = false;
    };

    home-manager.url = "github:nix-community/home-manager/release-25.11";
    home-manager.inputs.nixpkgs.follows = "nixpkgs";

    catppuccin.url = "github:catppuccin/nix/release-25.11";

    sops-nix.url = "github:Mic92/sops-nix";
    sops-nix.inputs.nixpkgs.follows = "nixpkgs";

    nixos-wsl.url = "github:nix-community/nixos-wsl";
    nixos-wsl.inputs.flake-compat.follows = "";
    nixos-wsl.inputs.nixpkgs.follows = "nixpkgs";

    ghostty.url = "github:ghostty-org/ghostty";

    # Latest Claude Code, auto-tracked hourly (within ~30 min of the npm release),
    # official native binary with the autoupdater pre-disabled for the read-only store.
    # Advances on `just update` (nix flake update) + rebuild; binary served from its
    # Cachix cache (configured in hosts/common/darwin-common.nix) so nothing compiles.
    claude-code.url = "github:sadjow/claude-code-nix";
    claude-code.inputs.nixpkgs.follows = "nixpkgs";

    # Latest stable Codex CLI, auto-tracked hourly from OpenAI's native releases.
    # Advances on `just update` + rebuild and is available for both configured hosts.
    codex-cli.url = "github:sadjow/codex-cli-nix";
    codex-cli.inputs.nixpkgs.follows = "nixpkgs";

    # Cross-agent skill sources. These remain pinned by flake.lock and are
    # exposed through each agent's native discovery mechanism.
    codex-plugin-cc = {
      url = "github:openai/codex-plugin-cc/db52e28f4d9ded852ab3942cea316258ae4ef346";
      flake = false;
    };
    # Impeccable design skill. Pinned to an immutable skill tag so `just update`
    # cannot move it away from the engine record in lib/impeccable.nix (#238 D1).
    impeccable = {
      url = "github:pbakaus/impeccable/skill-v4.5.0";
      flake = false;
    };

    # macOS Spotify patch source. Homebrew still owns the Spotify app itself;
    # this non-flake input only supplies the pinned SpotX-Bash script.
    spotx-bash = {
      url = "github:SpotX-Official/SpotX-Bash";
      flake = false;
    };
  };

  outputs =
    { ... }@inputs:
    with inputs;
    let
      inherit (self) outputs;

      # The platform package a project's CI fetches; every merge to main is a revision (ADR-system-005).
      platformPkgs =
        system:
        if system == "aarch64-darwin" then
          inputs.nixpkgs-darwin.legacyPackages.${system}
        else
          inputs.nixpkgs.legacyPackages.${system};

      dotnetSolution = system: import ./lib/agent-tools-dotnet.nix { pkgs = platformPkgs system; };

      myvars = import ./vars;
      stateVersion = "25.05";
      libx = import ./lib {
        inherit
          inputs
          outputs
          stateVersion
          myvars
          ;
      };
    in
    {

      packages = inputs.nixpkgs.lib.genAttrs [ "aarch64-darwin" "x86_64-linux" ] (system: {
        agy-cli = import ./lib/agy-cli.nix {
          pkgs = platformPkgs system;
        };
        workbench = import ./lib/workbench.nix {
          pkgs = platformPkgs system;
        };
        agent-platform = import ./lib/agent-tools.nix {
          pkgs = platformPkgs system;
          agentToolsDotnet = (dotnetSolution system).package;
          revision = {
            owner = "fagenorn";
            repo = "nix-config";
            rev = self.rev or null;
            narHash = self.narHash;
            lastModified = self.lastModified;
          };
        };
        agent-tools-dotnet = (dotnetSolution system).package;
      });

      checks = inputs.nixpkgs.lib.genAttrs [ "aarch64-darwin" "x86_64-linux" ] (
        system:
        let
          pkgs = import inputs.nixpkgs { inherit system; };
          configure = self.darwinConfigurations.eleven-m5.config.system.build.omlxConfigure;
        in
        {
          omlx-adapter = import ./lib/omlx-check.nix {
            inherit pkgs;
            omlxSource = inputs.omlx-tap;
            inherit (configure) modelSettings serverSettings;
          };
          agent-platform = import ./lib/agent-platform-check.nix {
            inherit pkgs;
            platform = self.packages.${system}.agent-platform;
            dotnet = self.packages.${system}.agent-tools-dotnet;
            standards = ./home/common/agent-skills/standards;
            manifest = ./home/common/agent-skills/platform-manifest.json;
          };
          agent-tools-dotnet-tests = (dotnetSolution system).tests;
          agent-tools-dotnet-prebuilt-sdk = import ./lib/agent-tools-dotnet-sdk-check.nix {
            inherit pkgs;
            package = self.packages.${system}.agent-tools-dotnet;
            tests = (dotnetSolution system).tests;
            dotnetTools = self.packages.${system}.agent-platform.dotnet-tools;
          };
          # Required through the `Nix Eval` job: the global agent corpus stays project-agnostic.
          agnostic-lint = pkgs.runCommand "agnostic-lint" { nativeBuildInputs = [ pkgs.python3 ]; } ''
            PYTHONPATH=${self}/python python3 -m agent_tools.delivery.agnostic_lint --root ${self}
            touch "$out"
          '';
        }
      );

      darwinConfigurations = {
        mbp = libx.mkDarwin {
          hostname = "mbp";
          username = myvars.username;
          system = "aarch64-darwin";
          inherit libx myvars;
        };
        eleven-m5 = libx.mkDarwin {
          hostname = "eleven-m5";
          username = myvars.username;
          system = "aarch64-darwin";
          inherit libx myvars;
        };
      };

      nixosConfigurations = {
        anis-desktop = libx.mkNixos {
          hostname = "anis-desktop";
          username = myvars.username;
          system = "x86_64-linux";
          inherit libx myvars;
        };
      };

    };

}
