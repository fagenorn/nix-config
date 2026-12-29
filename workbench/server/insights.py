"""Live provider quota telemetry (agy, claude, codex) and sprint cost/duration analytics."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .backends import BackendRegistry
from .db import ACTIVE_EXEC_STATUSES, Database

_CODEX_TAIL_BYTES = 256 * 1024


# Published per-1M-token API pricing table (USD): (input, cache_read, output_and_thinking)
MODEL_PRICING_PER_M: list[tuple[str, tuple[float, float, float]]] = [
    ("gemini-4-neon", (2.00, 0.20, 12.00)),
    ("orchestrator-neon", (2.00, 0.20, 12.00)),
    ("gemini-4-carbon", (1.25, 0.125, 10.00)),
    ("orchestrator", (1.25, 0.125, 10.00)),
    ("gemini-helium", (0.30, 0.03, 2.50)),
    ("gemini-4-hydrogen", (0.20, 0.02, 1.50)),
    ("gemini-3", (1.25, 0.125, 10.00)),
    ("claude-opus", (15.00, 1.50, 75.00)),
    ("opus", (15.00, 1.50, 75.00)),
    ("claude-sonnet", (3.00, 0.30, 15.00)),
    ("sonnet", (3.00, 0.30, 15.00)),
    ("claude-haiku", (1.00, 0.10, 5.00)),
    ("haiku", (1.00, 0.10, 5.00)),
    ("gpt-5", (2.50, 0.25, 10.00)),
    ("codex", (2.50, 0.25, 10.00)),
    ("o3", (2.00, 0.50, 8.00)),
    ("o4", (1.10, 0.275, 4.40)),
]

BACKEND_DEFAULT_PRICING: dict[str, tuple[float, float, float]] = {
    "agy": (2.00, 0.20, 12.00),
    "claude": (3.00, 0.30, 15.00),
    "codex": (2.50, 0.25, 10.00),
}


def pricing_for_model(backend: str, model: str) -> tuple[float, float, float]:
    low = (model or "").lower()
    for prefix, rates in MODEL_PRICING_PER_M:
        if prefix in low:
            return rates
    return BACKEND_DEFAULT_PRICING.get((backend or "").lower(), (2.00, 0.20, 12.00))


def _token_breakdown(
    *,
    backend: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    thinking_tokens: int = 0,
) -> tuple[int, int, int, float]:
    """Return (uncached_input, total_prompt_tokens, total_tokens, cache_hit_pct).

    `agy` (Gemini/Antigravity) and `claude` report `input_tokens` (uncached) and
    `cache_read_tokens` separately. `codex` reports `cached_input_tokens` inside
    `input_tokens`.
    """
    inp = max(0, int(input_tokens or 0))
    out = max(0, int(output_tokens or 0))
    cached = max(0, int(cache_read_tokens or 0))
    think = max(0, int(thinking_tokens or 0))
    if (backend or "").lower() == "codex" and inp >= cached:
        uncached_in = inp - cached
        total_prompt = inp
    else:
        uncached_in = inp
        total_prompt = inp + cached
    total_tokens = total_prompt + out + think
    cache_hit_pct = round((cached / total_prompt) * 100.0, 1) if total_prompt > 0 and cached > 0 else 0.0
    return uncached_in, total_prompt, total_tokens, cache_hit_pct


def estimate_api_cost_usd(
    *,
    backend: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    thinking_tokens: int = 0,
    reported_cost_usd: float = 0.0,
) -> float:
    """Return actual billed API cost if reported, else accurate API-equivalent USD estimate."""
    if reported_cost_usd and reported_cost_usd > 0:
        return round(float(reported_cost_usd), 4)
    in_rate, cache_rate, out_rate = pricing_for_model(backend, model)
    cached = max(0, int(cache_read_tokens or 0))
    uncached_in, _, _, _ = _token_breakdown(
        backend=backend,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cached,
        thinking_tokens=thinking_tokens,
    )
    out_total = max(0, int(output_tokens or 0)) + max(0, int(thinking_tokens or 0))
    cost = (uncached_in / 1_000_000.0) * in_rate + (cached / 1_000_000.0) * cache_rate + (out_total / 1_000_000.0) * out_rate
    return round(cost, 4)


def _parse_iso(ts: str) -> float | None:
    if not ts:
        return None
    try:
        clean = ts.strip()
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        return datetime.fromisoformat(clean).timestamp()
    except Exception:
        return None


def compute_duration_seconds(task: dict[str, Any], now_ts: float | None = None) -> float:
    """Return active execution seconds (excluding waiting/idle gaps) with legacy wall-clock fallback."""
    active_secs = float(task.get("active_seconds") or 0.0)
    active_since = str(task.get("active_since") or "").strip()
    if active_secs > 0.0 or active_since:
        total = max(0.0, active_secs)
        if active_since and task.get("status") in ACTIVE_EXEC_STATUSES:
            since_ts = _parse_iso(active_since)
            if since_ts is not None:
                cur_ts = now_ts if now_ts is not None else time.time()
                total += max(0.0, cur_ts - since_ts)
        return round(total, 1)

    # Legacy fallback for historical tasks/fixtures created before active_seconds tracking.
    start = _parse_iso(task.get("started_at") or task.get("created_at") or "")
    if start is None:
        return 0.0
    end = _parse_iso(task.get("finished_at") or "")
    if end is None:
        if task.get("status") in ("queued", "triaging", "planning", "swarming", "running", "verifying", "watching_ci", "shipping"):
            end = now_ts if now_ts is not None else time.time()
        else:
            end = _parse_iso(task.get("updated_at") or "") or start
    return max(0.0, round(end - start, 1))


# ---------------------------------------------------------------------------
# Live Provider Quota Collectors (agy, claude, codex)
# ---------------------------------------------------------------------------


def _fetch_agy_quota(backends: BackendRegistry) -> dict[str, Any]:
    agy = backends.agy
    bin_path = agy.binary()
    st = agy.status()
    base: dict[str, Any] = {
        "provider": "agy",
        "label": "Antigravity (Gemini)",
        "installed": bool(st.get("installed")),
        "authenticated": bool(st.get("authenticated")),
        "account": st.get("auth_detail", ""),
        "groups": [],
        "error": "",
    }
    if not bin_path or not st.get("authenticated"):
        return base
    try:
        r = subprocess.run(
            [bin_path, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=12,
            env=agy._env(),
        )
        if r.returncode != 0:
            base["error"] = (r.stderr or r.stdout or "agy usage failed").strip()[:220]
            return base
        data = json.loads(r.stdout or "{}")
        cmd_data = (data.get("command") or {}).get("data") or {}
        groups_out: list[dict[str, Any]] = []
        for g in cmd_data.get("groups") or []:
            buckets_out: list[dict[str, Any]] = []
            for b in g.get("buckets") or []:
                rem = b.get("remaining_fraction")
                rem_pct = round(float(rem) * 100.0, 1) if rem is not None else None
                buckets_out.append(
                    {
                        "id": b.get("id", ""),
                        "label": "5-hour" if b.get("window") == "5h" else ("Weekly" if b.get("window") == "weekly" else b.get("name", "")),
                        "window": b.get("window", ""),
                        "remaining_pct": rem_pct,
                        "used_pct": round(100.0 - rem_pct, 1) if rem_pct is not None else None,
                        "reset_time": b.get("reset_time", ""),
                        "description": b.get("description", ""),
                    }
                )
            groups_out.append(
                {
                    "name": g.get("name", ""),
                    "description": g.get("description", ""),
                    "buckets": buckets_out,
                }
            )
        base["groups"] = groups_out
        base["note"] = cmd_data.get("description", "")
    except Exception as exc:
        base["error"] = str(exc)[:220]
    return base


def _read_claude_credentials(profile_name: str, profile_dir: Path) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    # Always check on-disk .credentials.json (contains plan/tier and sometimes accessToken even on macOS)
    cred_file = profile_dir / ".credentials.json"
    if cred_file.is_file():
        try:
            parsed = json.loads(cred_file.read_text(errors="ignore").strip() or "{}")
            if isinstance(parsed, dict):
                merged = parsed
        except Exception:
            pass

    if platform.system() == "Darwin":
        service = "Claude Code-credentials"
        if profile_name != "default":
            digest = hashlib.sha256(str(profile_dir).encode("utf-8")).hexdigest()[:8]
            service = f"{service}-{digest}"
        try:
            r = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if r.returncode == 0 and r.stdout.strip():
                kc = json.loads(r.stdout.strip())
                if isinstance(kc, dict):
                    # Prefer keychain OAuth fields when present, preserving disk metadata as fallback
                    kc_oauth = kc.get("claudeAiOauth")
                    disk_oauth = merged.get("claudeAiOauth")
                    if isinstance(kc_oauth, dict) and isinstance(disk_oauth, dict):
                        kc["claudeAiOauth"] = {**disk_oauth, **{k: v for k, v in kc_oauth.items() if v}}
                    merged = {**merged, **kc}
        except Exception:
            pass
    return merged


def _fetch_single_claude_profile(profile_name: str, profile_dir: Path) -> dict[str, Any]:
    creds = _read_claude_credentials(profile_name, profile_dir)
    oauth = creds.get("claudeAiOauth") or {}
    token = oauth.get("accessToken") or ""

    cfg_path = (Path.home() / ".claude.json") if profile_name == "default" else (profile_dir / ".claude.json")
    email = ""
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(errors="ignore"))
            email = (cfg.get("oauthAccount") or {}).get("emailAddress") or ""
        except Exception:
            pass

    tier = str(oauth.get("rateLimitTier") or "")
    sub = str(oauth.get("subscriptionType") or "")
    plan = sub.capitalize() if sub else ""
    if "max_" in tier:
        import re

        m = re.search(r"max_(\d+x)", tier)
        if m:
            plan = f"Max {m.group(1)}"

    out: dict[str, Any] = {
        "name": profile_name,
        "email": email,
        "plan": plan,
        "signed_in": bool(token),
        "buckets": [],
        "error": "",
    }
    if not token:
        return out

    req = urllib.request.Request(
        "https://api.anthropic.com/api/oauth/usage",
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "swarm-console/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            usage = json.loads(resp.read().decode("utf-8"))
        for key, label, win in (
            ("five_hour", "5-hour", "5h"),
            ("seven_day", "Weekly", "weekly"),
        ):
            item = usage.get(key)
            if isinstance(item, dict):
                used = float(item.get("utilization") or 0.0)
                rem = max(0.0, min(100.0, round(100.0 - used, 1)))
                out["buckets"].append(
                    {
                        "id": f"claude-{profile_name}-{win}",
                        "label": label,
                        "window": win,
                        "used_pct": round(used, 1),
                        "remaining_pct": rem,
                        "reset_time": item.get("resets_at") or "",
                    }
                )
    except urllib.error.HTTPError as he:
        out["error"] = "Session expired" if he.code == 401 else f"HTTP {he.code}"
    except Exception as exc:
        out["error"] = str(exc)[:120]
    return out


def _fetch_claude_quota(backends: BackendRegistry) -> dict[str, Any]:
    st = backends.claude.status()
    base: dict[str, Any] = {
        "provider": "claude",
        "label": "Claude Code",
        "installed": bool(st.get("installed")),
        "authenticated": bool(st.get("authenticated")),
        "accounts": [],
        "error": "",
    }
    if not st.get("installed"):
        return base

    profiles: list[tuple[str, Path]] = [("default", Path.home() / ".claude")]
    p_root = Path.home() / ".claude-accounts" / "profiles"
    if p_root.is_dir():
        for child in sorted(p_root.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                profiles.append((child.name, child))

    try:
        with ThreadPoolExecutor(max_workers=min(6, max(1, len(profiles)))) as ex:
            results = list(ex.map(lambda item: _fetch_single_claude_profile(item[0], item[1]), profiles))
        # Show signed-in profiles first, keep default if none signed in
        signed = [r for r in results if r.get("signed_in") or r.get("email")]
        base["accounts"] = signed if signed else results[:1]
        if any(r.get("signed_in") for r in results):
            base["authenticated"] = True
    except Exception as exc:
        base["error"] = str(exc)[:200]
    return base


def _fetch_codex_quota(backends: BackendRegistry) -> dict[str, Any]:
    st = backends.codex.status()
    base: dict[str, Any] = {
        "provider": "codex",
        "label": "OpenAI Codex",
        "installed": bool(st.get("installed")),
        "authenticated": bool(st.get("authenticated")),
        "account": st.get("auth_detail", ""),
        "buckets": [],
        "credits_balance": None,
        "last_seen_at": "",
        "error": "",
    }
    if not st.get("installed"):
        return base

    sessions_dir = Path.home() / ".codex" / "sessions"
    if not sessions_dir.is_dir():
        return base
    try:
        entries: list[tuple[float, Path]] = []
        for p in sessions_dir.rglob("*.jsonl"):
            try:
                entries.append((p.stat().st_mtime, p))
            except OSError:
                continue
        entries.sort(key=lambda item: item[0], reverse=True)
        files = [p for _, p in entries[:5]]
        now_ts = time.time()
        for f in files:
            try:
                with f.open("rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    size = fh.tell()
                    start = max(0, size - _CODEX_TAIL_BYTES)
                    fh.seek(start)
                    raw_tail = fh.read()
            except OSError:
                continue
            if start > 0:
                nl = raw_tail.find(b"\n")
                if nl != -1:
                    raw_tail = raw_tail[nl + 1 :]
            lines = raw_tail.decode("utf-8", errors="ignore").splitlines()
            for ln in reversed(lines):
                if "rate_limits" not in ln:
                    continue
                try:
                    ev = json.loads(ln)
                except Exception:
                    continue
                if not isinstance(ev, dict):
                    continue
                payload = ev.get("payload") or {}
                if not isinstance(payload, dict):
                    continue
                rl = payload.get("rate_limits")
                if not isinstance(rl, dict):
                    continue
                base["last_seen_at"] = ev.get("timestamp", "")
                credits = rl.get("credits") or {}
                if isinstance(credits, dict) and credits.get("balance") is not None:
                    base["credits_balance"] = str(credits.get("balance"))
                buckets: list[dict[str, Any]] = []
                for key, label, win in (("primary", "5-hour", "5h"), ("secondary", "Weekly", "weekly")):
                    w = rl.get(key)
                    if isinstance(w, dict) and w.get("used_percent") is not None:
                        used = float(w["used_percent"])
                        reset_iso = ""
                        reset_ts: float | None = None
                        raw_reset = w.get("resets_at")
                        if raw_reset:
                            try:
                                reset_ts = float(raw_reset)
                                reset_iso = datetime.fromtimestamp(reset_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                            except Exception:
                                reset_iso = str(raw_reset)
                                reset_ts = _parse_iso(reset_iso)
                        expired = bool(reset_ts is not None and reset_ts <= now_ts)
                        if expired:
                            used = 0.0
                            rem = 100.0
                        else:
                            rem = max(0.0, min(100.0, round(100.0 - used, 1)))
                        buckets.append(
                            {
                                "id": f"codex-{win}",
                                "label": label,
                                "window": win,
                                "used_pct": round(used, 1),
                                "remaining_pct": rem,
                                "reset_time": reset_iso,
                                "expired": expired,
                            }
                        )
                if buckets or credits:
                    base["buckets"] = buckets
                    return base
    except Exception as exc:
        base["error"] = str(exc)[:180]
    return base


class InsightsService:
    """Caches live provider quotas (60s TTL + SWR + single-flight) and sprint cost/duration analytics."""

    def __init__(
        self,
        db: Database,
        backends: BackendRegistry,
        *,
        quota_ttl_seconds: float = 60.0,
        analytics_ttl_seconds: float = 15.0,
    ) -> None:
        self.db = db
        self.backends = backends
        self._quota_ttl = quota_ttl_seconds
        self._analytics_ttl = analytics_ttl_seconds
        self._lock = threading.Lock()
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._quota_inflight: threading.Event | None = None
        self._analytics_cache: dict[tuple[int | None, str | None, int], tuple[float, dict[str, Any]]] = {}

    def _fetch_all_quotas(self) -> dict[str, Any]:
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="wb-quota") as ex:
            f_agy = ex.submit(_fetch_agy_quota, self.backends)
            f_claude = ex.submit(_fetch_claude_quota, self.backends)
            f_codex = ex.submit(_fetch_codex_quota, self.backends)
            return {
                "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "agy": f_agy.result(),
                "claude": f_claude.result(),
                "codex": f_codex.result(),
            }

    def get_quotas(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        wait_ev: threading.Event | None = None
        do_fetch = False
        stale_payload: dict[str, Any] | None = None
        spawn_bg_ev: threading.Event | None = None
        prior_ts: float | None = None

        with self._lock:
            cached = self._quota_cache
            if not force_refresh and cached is not None:
                age = now - cached[0]
                if age < self._quota_ttl:
                    return cached[1]
                # Stale-while-revalidate: serve stale immediately and refresh once in background.
                stale_payload = cached[1]
                if self._quota_inflight is None:
                    spawn_bg_ev = threading.Event()
                    self._quota_inflight = spawn_bg_ev
            else:
                prior_ts = cached[0] if cached is not None else None
                if self._quota_inflight is not None:
                    wait_ev = self._quota_inflight
                else:
                    wait_ev = threading.Event()
                    self._quota_inflight = wait_ev
                    do_fetch = True

        if stale_payload is not None:
            if spawn_bg_ev is not None:
                def _bg_refresh(ev: threading.Event) -> None:
                    try:
                        payload = self._fetch_all_quotas()
                        with self._lock:
                            self._quota_cache = (time.monotonic(), payload)
                    except Exception:
                        pass
                    finally:
                        with self._lock:
                            if self._quota_inflight is ev:
                                self._quota_inflight = None
                        ev.set()

                try:
                    threading.Thread(target=_bg_refresh, args=(spawn_bg_ev,), name="wb-quota-swr", daemon=True).start()
                except Exception:
                    with self._lock:
                        if self._quota_inflight is spawn_bg_ev:
                            self._quota_inflight = None
                    spawn_bg_ev.set()
            return stale_payload

        if not do_fetch:
            assert wait_ev is not None
            wait_ev.wait(timeout=30.0)
            with self._lock:
                if self._quota_cache is not None and (not force_refresh or self._quota_cache[0] != prior_ts):
                    return self._quota_cache[1]
            # Fallback if leader failed without populating cache or force_refresh saw unchanged prior_ts
            payload = self._fetch_all_quotas()
            with self._lock:
                self._quota_cache = (time.monotonic(), payload)
            return payload

        assert wait_ev is not None
        try:
            payload = self._fetch_all_quotas()
            with self._lock:
                self._quota_cache = (time.monotonic(), payload)
            return payload
        finally:
            with self._lock:
                if self._quota_inflight is wait_ev:
                    self._quota_inflight = None
            wait_ev.set()

    def get_analytics(self, *, days: int | None = None, project_id: str | None = None) -> dict[str, Any]:
        version = int(getattr(self.db, "_analytics_version", 0))
        cache_key = (days, project_id, version)
        now_mono = time.monotonic()
        with self._lock:
            entry = self._analytics_cache.get(cache_key)
            if entry is not None and (now_mono - entry[0]) < self._analytics_ttl:
                return entry[1]

        now_ts = time.time()
        since_iso = (
            (datetime.fromtimestamp(now_ts, tz=timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            if (days and days > 0)
            else None
        )
        tasks = self.db.list_tasks_for_analytics(project_id=project_id, since_iso=since_iso)
        swarm_parent_ids = self.db.list_swarm_parent_ids()
        ask_threads = self.db.list_ask_threads_for_analytics(project_id=project_id, since_iso=since_iso)

        rows: list[dict[str, Any]] = []
        by_project: dict[str, dict[str, Any]] = {}
        by_model: dict[str, dict[str, Any]] = {}

        total_cost = 0.0
        total_in = 0
        total_out = 0
        total_cache = 0
        total_think = 0
        durations: list[float] = []
        completed_count = 0
        active_count = 0
        failed_count = 0
        swarm_missions = 0

        for t in tasks:
            is_swarm_parent = t["id"] in swarm_parent_ids
            dur = compute_duration_seconds(t, now_ts=now_ts)
            inp = int(t.get("input_tokens") or 0)
            out = int(t.get("output_tokens") or 0)
            cache = int(t.get("cache_read_tokens") or 0)
            think = int(t.get("thinking_tokens") or 0)
            backend_id = t.get("backend", "agy")
            _, total_prompt, run_total_tokens, cache_hit_pct = _token_breakdown(
                backend=backend_id,
                input_tokens=inp,
                output_tokens=out,
                cache_read_tokens=cache,
                thinking_tokens=think,
            )
            est_cost = estimate_api_cost_usd(
                backend=backend_id,
                model=t.get("model", ""),
                input_tokens=inp,
                output_tokens=out,
                cache_read_tokens=cache,
                thinking_tokens=think,
                reported_cost_usd=float(t.get("cost_usd") or 0.0),
            )

            total_cost += est_cost
            total_in += total_prompt
            total_out += out
            total_cache += cache
            total_think += think

            pname = t.get("project_name") or t.get("project_id") or "Unknown"
            p_agg = by_project.setdefault(
                t["project_id"],
                {
                    "project_id": t["project_id"],
                    "project_name": pname,
                    "runs": 0,
                    "completed": 0,
                    "total_duration_seconds": 0.0,
                    "total_tokens": 0,
                    "estimated_cost_usd": 0.0,
                },
            )
            p_agg["total_tokens"] += run_total_tokens
            p_agg["estimated_cost_usd"] += est_cost

            mkey = f"{backend_id}/{t.get('model') or 'default'}"
            if not is_swarm_parent or run_total_tokens > 0 or est_cost > 0:
                m_agg = by_model.setdefault(
                    mkey,
                    {
                        "key": mkey,
                        "backend": backend_id,
                        "model": t.get("model") or "default",
                        "runs": 0,
                        "total_tokens": 0,
                        "estimated_cost_usd": 0.0,
                    },
                )
                m_agg["total_tokens"] += run_total_tokens
                m_agg["estimated_cost_usd"] += est_cost
            else:
                m_agg = None

            if is_swarm_parent:
                # Swarm parent wrappers orchestrate child workers; exclude from run/duration double-counting.
                swarm_missions += 1
                continue

            st = t.get("status", "")
            if st in ("shipped", "ready"):
                completed_count += 1
            elif st in ("queued", "triaging", "planning", "swarming", "running", "verifying", "watching_ci", "shipping"):
                active_count += 1
            elif st == "failed":
                failed_count += 1

            if dur > 0:
                durations.append(dur)

            p_agg["runs"] += 1
            if st in ("shipped", "ready"):
                p_agg["completed"] += 1
            p_agg["total_duration_seconds"] += dur

            if m_agg is not None:
                m_agg["runs"] += 1

            rows.append(
                {
                    "id": t["id"],
                    "title": t["title"],
                    "project_id": t["project_id"],
                    "project_name": pname,
                    "parent_task_id": t.get("parent_task_id", ""),
                    "status": st,
                    "created_by": t.get("created_by", ""),
                    "backend": backend_id,
                    "model": t.get("model", ""),
                    "duration_seconds": dur,
                    "input_tokens": total_prompt,
                    "output_tokens": out,
                    "cache_read_tokens": cache,
                    "thinking_tokens": think,
                    "total_tokens": run_total_tokens,
                    "cache_hit_pct": cache_hit_pct,
                    "estimated_cost_usd": est_cost,
                    "created_at": t.get("created_at", ""),
                    "started_at": t.get("started_at", ""),
                    "finished_at": t.get("finished_at", ""),
                }
            )

        # Quick Ask token & cost accounting
        qa_threads = len(ask_threads)
        qa_in = 0
        qa_out = 0
        qa_cache = 0
        qa_think = 0
        qa_cost = 0.0
        for a in ask_threads:
            a_inp = int(a.get("input_tokens") or 0)
            a_out = int(a.get("output_tokens") or 0)
            a_cache = int(a.get("cache_read_tokens") or 0)
            a_think = int(a.get("thinking_tokens") or 0)
            a_backend = a.get("backend", "agy")
            _, a_prompt, _, _ = _token_breakdown(
                backend=a_backend,
                input_tokens=a_inp,
                output_tokens=a_out,
                cache_read_tokens=a_cache,
                thinking_tokens=a_think,
            )
            a_est = estimate_api_cost_usd(
                backend=a_backend,
                model=a.get("model", ""),
                input_tokens=a_inp,
                output_tokens=a_out,
                cache_read_tokens=a_cache,
                thinking_tokens=a_think,
                reported_cost_usd=float(a.get("cost_usd") or 0.0),
            )
            qa_in += a_prompt
            qa_out += a_out
            qa_cache += a_cache
            qa_think += a_think
            qa_cost += a_est
        qa_total_tokens = qa_in + qa_out + qa_think

        avg_dur = round(sum(durations) / len(durations), 1) if durations else 0.0
        med_dur = round(float(statistics.median(durations)), 1) if durations else 0.0
        total_runs = len(rows)
        cache_eff = round((total_cache / total_in) * 100.0, 1) if total_in > 0 else 0.0

        project_list = sorted(
            [
                {
                    **v,
                    "avg_duration_seconds": round(v["total_duration_seconds"] / v["runs"], 1) if v["runs"] else 0.0,
                    "total_duration_seconds": round(v["total_duration_seconds"], 1),
                    "estimated_cost_usd": round(v["estimated_cost_usd"], 2),
                }
                for v in by_project.values()
            ],
            key=lambda x: -x["estimated_cost_usd"],
        )
        model_list = sorted(
            [{**v, "estimated_cost_usd": round(v["estimated_cost_usd"], 2)} for v in by_model.values()],
            key=lambda x: -x["estimated_cost_usd"],
        )

        result = {
            "summary": {
                "total_runs": total_runs,
                "swarm_missions": swarm_missions,
                "completed_runs": completed_count,
                "active_runs": active_count,
                "failed_runs": failed_count,
                "total_tokens": total_in + total_out + total_think,
                "input_tokens": total_in,
                "output_tokens": total_out,
                "cache_read_tokens": total_cache,
                "thinking_tokens": total_think,
                "cache_hit_pct": cache_eff,
                "estimated_cost_usd": round(total_cost, 2),
                "avg_cost_usd": round(total_cost / total_runs, 2) if total_runs else 0.0,
                "avg_duration_seconds": avg_dur,
                "median_duration_seconds": med_dur,
                "total_duration_seconds": round(sum(durations), 1),
                "quick_ask_threads": qa_threads,
                "quick_ask_tokens": qa_total_tokens,
                "quick_ask_cost_usd": round(qa_cost, 2),
            },
            "quick_ask": {
                "threads": qa_threads,
                "total_tokens": qa_total_tokens,
                "input_tokens": qa_in,
                "output_tokens": qa_out,
                "cache_read_tokens": qa_cache,
                "thinking_tokens": qa_think,
                "estimated_cost_usd": round(qa_cost, 2),
            },
            "by_project": project_list,
            "by_model": model_list,
            "sprints": rows[:100],
        }
        with self._lock:
            if len(self._analytics_cache) >= 32:
                self._analytics_cache.clear()
            self._analytics_cache[cache_key] = (time.monotonic(), result)
        return result
