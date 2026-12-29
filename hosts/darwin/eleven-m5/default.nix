{
  config,
  lib,
  pkgs,
  unstablePkgs,
  username,
  ...
}:
let
  # Teammates who reach this Studio over the elevenyellow.org.github tailnet; SSH with the listed
  # keys is the only remote way in. An entry nix-darwin creates is a standard account with no password; admin rights
  # and a password (e.g. from `sysadminctl -addUser ... -admin`) are left alone, since the admin
  # group is not declared here. Reuse an existing account's uid, or pick an unused one above 500
  # (`dscl . -list /Users UniqueID`), e.g.
  #   { name = "jdoe"; uid = 600; keys = [ "ssh-ed25519 AAAA... jdoe@laptop" ]; }
  teammates = [
    {
      name = "selo";
      uid = 503;
      keys = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIP5yoVHIP1/z2Gx7BsvVBq5mOlXHWnz5DaEYfhtICm9i j@elevenyellow.com"
      ];
    }
    {
      name = "roly";
      uid = 504;
      keys = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIC/QyaSN3ayfssYqtalgdGpcjIh2Idvzi58ui4fnI20y roly@elevenyellow.com"
      ];
    }
    {
      name = "lucas";
      uid = 505;
      keys = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJqftZNz8v3qKDBrOD7BADByst/ApLYgNSeclMk9gFKm lucas@elevenyellow-macstudio"
      ];
    }
  ];
  # To revoke someone, move their name from `teammates` to here: nix-darwin then deletes the
  # account and its home, and they are taken out of com.apple.access_ssh.
  formerTeammates = [ ];

  # The owner's key (the sops-managed ~/.ssh/id_ed25519). sshd reads only declared keys.
  ownerKeys = [
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICvwSkG1C56YfXa6z8bnb0z9tkts56ZNmkVjibSsftvP"
  ];
in
{
  imports = [
    ./background-load.nix
    ./china-vpn.nix
    ./omlx.nix
    ./jarbird-private-link.nix
    ./docker.nix
    ./github-runners.nix
    ./memory-watch.nix
  ];

  # Nobody is logged in at the screen as the owner and automatic login stays off, so launchd
  # never loads login agents here: run the owner's services as boot daemons (issue 1290).
  ownerServices.atBoot = true;

  # Serve Workbench (model-agnostic Agent Console) on port 27184 + Tailscale Unix socket.
  ownerServices.console = true;
  ownerServices.claudeCacheProxy = false;
  ownerServices.verifyPending = false;

  # The memory budget (memory-budget.nix) with the runner count the configuration declares.
  system.build.memoryBudget = import ./memory-budget.nix // {
    ciRunners = builtins.length (builtins.attrNames config.services.github-runners);
  };

  # mkDarwin sets HostName and LocalHostName; Tailscale names the node after the Computer Name.
  networking.computerName = "eleven-m5";

  # A shared server (oMLX, Docker, CI runners, teammate SSH): never sleep, and come back on its own.
  # The display may still sleep.
  power.sleep.computer = "never";
  power.restartAfterPowerFailure = true;
  power.restartAfterFreeze = true;

  # The owner runs sudo without a password here, as on anis-desktop, so a merged change can be
  # switched in headless (just switch runs sudo darwin-rebuild) by the owner's sessions and the
  # verify-pending runner. On this shared host that makes anything running as the owner root,
  # including access to teammates' homes; teammates and _github-runner are unaffected. Only the
  # owner's key reaches the account (key-only SSH below). mbp keeps Touch ID sudo.
  security.sudo.extraConfig = ''
    ${username} ALL=(ALL) NOPASSWD: ALL
  '';

  # Tailscale as the tailscaled system daemon, not the menu-bar app (the tailscale-app cask is
  # MBP-only): the app is controlled by one logged-in user's session, which on this multi-user
  # Mac locks the others out, and it does not run without a login. The daemon starts at boot
  # with no session; drive it as root (`sudo tailscale up`, `sudo tailscale switch`).
  # Coming back unattended needs FileVault off (set by hand). Keep automatic login off: no
  # session is needed, and one would sit unlocked at the console.
  services.tailscale.enable = true;
  # From nixpkgs-unstable: 25.11's tailscale lags upstream and misses its security fixes
  # (https://tailscale.com/security-bulletins). It stays patched only while `just update` keeps
  # advancing nixpkgs-unstable, so run it at least monthly.
  services.tailscale.package = unstablePkgs.tailscale;

  system.defaults.dock.persistent-apps = [
    "/Applications/Helium.app"
    "/Applications/Ghostty.app"
  ];

  # Remote Login, key-only, and only with keys declared here: nix-darwin serves them through
  # AuthorizedKeysCommand, and `AuthorizedKeysFile none` ignores ~/.ssh/authorized_keys, so a
  # key someone adds to their own home cannot outlive their entry. nix-darwin writes this into
  # /etc/ssh/sshd_config.d, which macOS includes before its own defaults; the first value wins.
  # SetEnv hands sessions TERMINFO_DIRS before the login shell starts: Apple's /bin/zsh looks up
  # TERM once at startup and does not recover when /etc/zshenv exports TERMINFO_DIRS later, so a
  # TERM such as xterm-ghostty that only the system profile provides would leave ZLE without a
  # terminal definition. /etc/zshenv still replaces it with nix-darwin's full list.
  services.openssh = {
    enable = true;
    extraConfig = ''
      PasswordAuthentication no
      KbdInteractiveAuthentication no
      AuthorizedKeysFile none
      SetEnv TERMINFO_DIRS=/run/current-system/sw/share/terminfo:/usr/share/terminfo
    '';
  };

  users.knownUsers = map (t: t.name) teammates ++ formerTeammates;
  users.users =
    lib.listToAttrs (
      map (t: {
        inherit (t) name;
        value = {
          inherit (t) uid;
          home = "/Users/${t.name}";
          createHome = true;
          shell = pkgs.zsh;
          openssh.authorizedKeys.keys = t.keys;
        };
      }) teammates
    )
    // {
      ${username}.openssh.authorizedKeys.keys = ownerKeys;
    };

  # When Remote Login is limited to "Only these users", macOS checks the com.apple.access_ssh
  # group, so a declared teammate would still be refused. Add each one and drop former ones;
  # a no-op when the group does not exist (Remote Login open to all users).
  system.activationScripts.postActivation.text = ''
    if /usr/bin/dscl . -read /Groups/com.apple.access_ssh >/dev/null 2>&1; then
      : # both lists may be empty
      ${lib.concatMapStrings (t: ''
        /usr/sbin/dseditgroup -o edit -a ${t.name} -t user com.apple.access_ssh
      '') teammates}
      ${lib.concatMapStrings (name: ''
        /usr/sbin/dseditgroup -o edit -d ${name} -t user com.apple.access_ssh || true
      '') formerTeammates}
    fi
  '';
}
