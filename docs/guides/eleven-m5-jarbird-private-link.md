# Private Direct Link: JarBird Production VPS ↔ `eleven-m5` oMLX

## Architecture

Eliminates the Cloudflare Access + `cloudflared` tunnel hop (`ams20` hairpin detour, +60–270 ms TTFB/connect overhead, QUIC idle reconnects, and proxy jitter) while keeping oMLX strictly private and keeping `com.jarbird.omlx-tunnel` (`cloudflared`) intact as a fallback until cutover is verified.

```text
JarBird VPS (tag:jarbird-prod)
   │  Direct WireGuard UDP over Tailscale (encrypted peer-to-peer; zero DERP relay)
   ▼
https://eleven-m5.tail9eece7.ts.net:8444
   │  Tailscale Serve `--tls-terminated-tcp=8444` (tailnet-only; non-Funnel port outside
   │  {443, 8443, 10000}; valid Let's Encrypt cert; raw TCP passthrough — zero HTTP proxy
   │  buffering; preserves SSE headers verbatim)
   ▼
tcp://127.0.0.1:8000 (org.nixos.omlx)
   │  oMLX Bearer API key authentication (`OMLX_API_KEY`) enforced on every request
   ▼
oMLX streaming (`server.burst_decode_mode = "off"`, `Cache-Control: no-cache, no-transform`)
```

### Security & Isolation Guarantees

1. **Structurally never publicly exposed:** Tailscale Serve listens only on the tailnet interface (`100.114.0.34:8444` / `fd7a:115c:a1e0::4236:23:8444`). Port `8444` is outside Tailscale Funnel's allowed ports (`443`, `8443`, `10000`), making accidental public internet exposure via Funnel impossible at the Tailscale control plane. `jarbird-omlx-private-link apply` and `status` also fail closed if any Funnel entry is present.
2. **Strict least-privilege ACL (`tag:jarbird-prod`):** The VPS joins the tailnet as a tagged non-user node (`--ssh=false --accept-routes=false`). Tailnet ACLs grant `tag:jarbird-prod` **only** `tcp:8444` on `eleven-m5` (IPv4 and IPv6). Native Tailscale ACL `tests` fail closed if `tag:jarbird-prod` can reach `:22` (SSH), `:443` (Workbench guest socket), `:8000`, `:27184`, or any other tailnet node on IPv4 or IPv6.
3. **Defense-in-depth on `eleven-m5`:**
   - `jarbird-omlx-private-link apply` verifies local `http://127.0.0.1:8000/v1/models` returns HTTP `401` before exposing port `8444`, verifies valid CA-trusted TLS + HTTP `401` afterward, and automatically rolls back port `8444` if any post-apply check fails.
   - Port `443` (Workbench guest console Unix socket, ADR-console-077) is never touched by `apply` or `remove`, and rejects tagged nodes because they carry no colleague login header.
   - `sshd` accepts only declared human SSH keys (`AuthorizedKeysFile none`).
   - The `jarbird-omlx-private-link` wrapper pins `--port`, `--upstream-port`, `--tailscale-bin`, and `--vps-tag` before subcommand dispatch so callers cannot override them under `sudo`.
4. **Fallback preserved:** `com.jarbird.omlx-tunnel` (`cloudflared` → `omlx-m5.jarbird.com`) stays running and unmodified until cutover is verified.

### Boot & Sleep Resilience (matches JarBird `docs/guides/deploy.md`)

- `com.tailscale.tailscaled` is a boot LaunchDaemon (`services.tailscale.enable = true`, wrapped in `/bin/wait4path /nix/store`) and persists Serve config across reboots.
- `org.nixos.omlx` is a boot LaunchDaemon (`RunAtLoad = true`, `KeepAlive = true`), gated by `memory-floor`, with `memory_guard_tier = "custom"` at `192 GiB`.
- `power.sleep.computer = "never"`, `power.restartAfterPowerFailure = true`, `power.restartAfterFreeze = true`, FileVault off.
- Setting `jarbirdPrivateLink.enable = true` in `hosts/darwin/eleven-m5/default.nix` adds a boot-safe LaunchDaemon (`org.nixos.jarbird-omlx-private-link`, using `command` for `/bin/wait4path /nix/store`, with `KeepAlive.SuccessfulExit = false` and `ThrottleInterval = 30`) that retries until `tailscaled` is online and Serve port `8444` is converged, then exits cleanly.

---

## Owner-Only Activation Procedure

> All live networking, ACL, and `just switch` steps require explicit owner execution.

### 1. Apply the least-privilege Tailscale ACL first (before joining the VPS)

Generate the exact ACL JSON (including built-in IPv4 + IPv6 deny tests) on `eleven-m5`:

```bash
jarbird-omlx-private-link acl-snippet
```

> [!WARNING]
> Tailscale merges legacy `"acls"` and `"grants"` by **union**. Remove or replace any default `"acls": [{"action": "accept", "src": ["*"], "dst": ["*:*"]}]` wildcard rule when adopting `"grants"`, otherwise `tag:jarbird-prod` will silently inherit `*:*` access. Before replacing `"src": ["*"]` with `"src": ["autogroup:member"]`, audit whether any other tagged nodes exist on the tailnet and add explicit grants for them if needed. Always include the generated `"tests"` block so Tailscale refuses to save any policy that exposes `:22`, `:443`, `:8000`, or `:27184` to `tag:jarbird-prod`.

### 2. Join the JarBird production VPS as `tag:jarbird-prod`

Create a pre-authorized auth key scoped exclusively to `tag:jarbird-prod` (key expiry disabled for headless prod). On the VPS:

```bash
sudo tailscale up \
  --auth-key="<preauth-key-for-tag:jarbird-prod>" \
  --hostname="jarbird-prod" \
  --ssh=false \
  --accept-routes=false
```

Confirm direct UDP peer connectivity (not DERP) from the VPS:

```bash
tailscale ping --c 3 eleven-m5.tail9eece7.ts.net
```

### 3. Switch `nix-config` and stage the port-8444 Serve listener on `eleven-m5`

```bash
just switch
sudo jarbird-omlx-private-link apply
jarbird-omlx-private-link status
```

To make boot reconciliation declarative in `nix-config`, set `jarbirdPrivateLink.enable = true;` in `hosts/darwin/eleven-m5/default.nix` and run `just switch`.

### 4. Verify DNS, routing, and streaming from BOTH the VPS host and the `jarbird` Docker container

`eleven-m5.tail9eece7.ts.net` resolves only via Tailscale MagicDNS (`100.100.100.100`), not public DNS. Because JarBird runs on a Docker bridge network (`10.122.0.0/24`), verify that the `jarbird` container can both resolve `eleven-m5.tail9eece7.ts.net` (via MagicDNS / Docker DNS forwarding) and route `10.122.0.0/24 -> tailscale0` (host firewall / NAT masquerade on `tailscale0`):

- From the VPS host (and from inside the `jarbird` container):
  ```bash
  curl -sS -o /dev/null -w '%{http_code}\n' https://eleven-m5.tail9eece7.ts.net:8444/v1/models
  ```
  Expect `401` with valid Let's Encrypt TLS.
- Confirm SSH `:22`, Workbench `:443`, and raw `:8000` are blocked by Tailscale ACLs (connection timeout/refused).
- Benchmark a streaming `/v1/chat/completions` call to `https://eleven-m5.tail9eece7.ts.net:8444/v1/chat/completions` and verify `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`, and per-token chunk cadence.

### 5. Cut over JarBird in place with instant zero-downtime rollback

JarBird (`ca5a9b0f7+`) supports atomic in-place endpoint updates on the existing `eleven-m5` upstream — no duplicate host registration is needed, existing model bindings (`jarbird/abliterated`) stay intact, and the same Bearer `OMLX_API_KEY` continues to be used. Once container smoke checks pass, switch `eleven-m5` to the direct Tailscale Serve endpoint and clear its Cloudflare Access service-token requirement:

```bash
jb-host hosts endpoint eleven-m5 https://eleven-m5.tail9eece7.ts.net:8444 --clear-access
```

Because `com.jarbird.omlx-tunnel` (`cloudflared` → `omlx-m5.jarbird.com`) stays running on `eleven-m5`, you can roll back instantaneously at any time by restoring the Cloudflare tunnel URL and its Access service token:

```bash
jb-host hosts endpoint eleven-m5 https://omlx-m5.jarbird.com --with-access < .secrets/omlx_access_service_token
```

If you also want to tear down the tailnet-only listener on `eleven-m5`, run:

```bash
sudo jarbird-omlx-private-link remove
```
