"""Focused behavioral tests for Wave 3B-1: API/SSE/Insights hardening, Quick Ask races, and Voice STT."""

from __future__ import annotations

import gzip
import http.client
import json
import os
import queue
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from workbench.server import insights as insights_mod
from workbench.server import transcribe as transcribe_mod
from workbench.server.api import WorkbenchApp, WorkbenchServer, _commit_range_diff
from workbench.server.backends import AgentBackend, AgyBackend, BackendRegistry, TokenUsage, TurnResult
from workbench.server.db import Database, EventQueue
from workbench.server.projects import onboard_local_project
from workbench.server.prompts import ASK_TIMEOUT_SECONDS, build_sprint_from_ask_thread
from workbench.server.runner import TaskRunner

TIER = "fast"


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@workbench.local"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Workbench Test"], check=True)
    (path / "README.md").write_text("# Demo\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init", "--no-gpg-sign"], check=True, capture_output=True)
    return path


def _make_pcm_wav(
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
    samples: list[int] | None = None,
    duration_seconds: float = 0.05,
) -> bytes:
    if samples is None:
        n = max(1, int(sample_rate * duration_seconds))
        samples = [0] * (n * channels)
    if sample_width == 2:
        pcm = struct.pack(f"<{len(samples)}h", *samples)
    elif sample_width == 3:
        pcm = b"".join(int(s).to_bytes(3, "little", signed=True) for s in samples)
    else:
        raise ValueError("Unsupported sample_width")
    byte_rate = sample_rate * channels * sample_width
    block_align = channels * sample_width
    bits_per_sample = sample_width * 8
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        len(pcm),
    )
    return header + pcm


class _StubBackend(AgentBackend):
    def __init__(self, bid: str, *, delay: float = 0.0, default_mod: str = "gemini-4-neon-high") -> None:
        self.id = bid
        self.label = f"Stub {bid}"
        self.delay = delay
        self._default_mod = default_mod
        self.status_calls = 0

    def binary(self) -> str | None:
        return "/usr/bin/true"

    def default_model(self) -> str:
        return self._default_mod

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": self._default_mod, "label": self._default_mod}] if self._default_mod else []

    def status(self) -> dict[str, Any]:
        self.status_calls += 1
        if self.delay > 0:
            time.sleep(self.delay)
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": True,
            "version": f"1.{self.status_calls}",
            "auth_detail": "ok",
            "binary": "/usr/bin/true",
            "models": self.list_models(),
        }

    def run_turn(self, **kwargs: Any) -> TurnResult:
        return TurnResult(ok=True, text="ok")


class Wave3B1HardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-w3b1-"))
        self.data_dir = self.tmp / "data"
        self.static_dir = self.tmp / "static"
        self.static_dir.mkdir(parents=True, exist_ok=True)
        (self.static_dir / "index.html").write_text("<html><body>" + ("Hello Swarm! " * 80) + "</body></html>")
        (self.static_dir / "assets").mkdir(exist_ok=True)
        (self.static_dir / "assets" / "app.js").write_text("console.log('" + ("x" * 1024) + "');\n")

        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry()
        self.stub_agy = _StubBackend("agy")
        self.stub_claude = _StubBackend("claude", default_mod="sonnet")
        self.stub_codex = _StubBackend("codex", default_mod="gpt-5.4")
        self.backends._map = {"agy": self.stub_agy, "claude": self.stub_claude, "codex": self.stub_codex}
        self.runner = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        self.runner._recovery_backoff_seconds = 0.01
        self.app = WorkbenchApp(
            db=self.db,
            backends=self.backends,
            runner=self.runner,
            static_dir=self.static_dir,
            data_dir=self.data_dir,
            warmup_stt=False,
        )
        self.server = WorkbenchServer(self.app, host="127.0.0.1", port=0)
        self.server.start()
        self.base = f"http://127.0.0.1:{self.server.port}"

    def tearDown(self) -> None:
        self.server.stop()

    def _raw_get(self, path: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, raw
        finally:
            conn.close()

    def _post_json(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        try:
            conn.request("POST", path, body=data, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 4. HTTP gzip compression
    # ------------------------------------------------------------------

    def test_http_gzip_compression_and_mime_exclusions(self) -> None:
        """Gzip compresses >=512B JSON and static text/JS when accepted, skips <512B and already-compressed binaries."""
        # 1. Large JSON (>=512B) compressed when Accept-Encoding: gzip
        code, hdrs, raw = self._raw_get("/api/bootstrap", headers={"Accept-Encoding": "gzip, deflate"})
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("content-encoding"), "gzip")
        self.assertEqual(hdrs.get("vary"), "Accept-Encoding")
        decoded = json.loads(gzip.decompress(raw).decode("utf-8"))
        self.assertIn("backends", decoded)

        # 2. Without gzip (or q=0) -> uncompressed
        code2, hdrs2, raw2 = self._raw_get("/api/bootstrap", headers={"Accept-Encoding": "gzip;q=0"})
        self.assertEqual(code2, 200)
        self.assertNotIn("content-encoding", hdrs2)
        self.assertIn("backends", json.loads(raw2.decode("utf-8")))

        # 3. Small JSON (<512B) -> NOT compressed even when Accept-Encoding: gzip
        code3, hdrs3, raw3 = self._raw_get("/api/health", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(code3, 200)
        self.assertLess(len(raw3), 512)
        self.assertNotIn("content-encoding", hdrs3)

        # 4. Large static JS (>=512B) -> gzip compressed
        code4, hdrs4, raw4 = self._raw_get("/assets/app.js", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(code4, 200)
        self.assertEqual(hdrs4.get("content-encoding"), "gzip")
        self.assertEqual(hdrs4.get("vary"), "Accept-Encoding")
        self.assertIn("console.log", gzip.decompress(raw4).decode("utf-8"))

        # 5. Already-compressed PNG and octet-stream attachments >=512B -> NOT gzip compressed
        png_data = b"\x89PNG\r\n\x1a\n" + (b"\x01\x02\x03\x04" * 300)
        att_png = self.db.save_attachment(
            attachments_dir=self.app.attachments_dir,
            filename="shot.png",
            mime="image/png",
            data=png_data,
        )
        code5, hdrs5, raw5 = self._raw_get(f"/api/attachments/{att_png['id']}", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(code5, 200)
        self.assertNotIn("content-encoding", hdrs5)
        self.assertEqual(raw5, png_data)

        bin_data = b"\x00\xff" * 400
        att_bin = self.db.save_attachment(
            attachments_dir=self.app.attachments_dir,
            filename="blob.bin",
            mime="application/octet-stream",
            data=bin_data,
        )
        code6, hdrs6, raw6 = self._raw_get(f"/api/attachments/{att_bin['id']}", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(code6, 200)
        self.assertNotIn("content-encoding", hdrs6)
        self.assertEqual(raw6, bin_data)

    # ------------------------------------------------------------------
    # 5. Compact task list projection
    # ------------------------------------------------------------------

    def test_compact_task_list_projection(self) -> None:
        """/api/bootstrap and /api/tasks omit heavy multi-KB columns while /api/tasks/<id> preserves them."""
        repo = _init_repo(self.tmp / "compact-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="compact-demo", verify_cmd="", ship_mode="manual")
        big_prompt = "PROMPT_PAYLOAD_" + ("A" * 5000)
        big_plan = "PLAN_TEXT_" + ("B" * 5000)
        big_plan_json = json.dumps({"summary": "C" * 3000, "steps": [], "impact": "", "risks": []})
        big_summary_json = json.dumps({"headline": "D" * 3000, "what_changed": ["x"], "why_it_matters": "y", "status_note": "z"})

        task = self.db.create_task(project_id=proj["id"], title="Compact check", prompt=big_prompt, backend="agy", model="neon-high")
        self.db.update_task(
            task["id"],
            {
                "plan_text": big_plan,
                "plan_json": big_plan_json,
                "summary_json": big_summary_json,
                "diff_summary": "+10 -2",
                "pr_url": "https://github.com/o/r/pull/12",
                "input_tokens": 1234,
                "output_tokens": 567,
                "cost_usd": 0.12,
            },
        )
        self.db.add_questions(task["id"], [{"question": "Pick one?", "options": ["A", "B"], "recommended": "A"}], project_id=proj["id"])

        for endpoint in ("/api/bootstrap", "/api/tasks"):
            code, _h, raw = self._raw_get(endpoint)
            self.assertEqual(code, 200)
            payload = json.loads(raw.decode("utf-8"))
            rows = [r for r in payload["tasks"] if r["id"] == task["id"]]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["prompt"], "")
            self.assertEqual(row["plan_text"], "")
            self.assertEqual(row["plan_json"], "")
            self.assertEqual(row["summary_json"], "")
            # Essential UI list fields remain intact
            self.assertEqual(row["title"], "Compact check")
            self.assertEqual(row["project_name"], "compact-demo")
            self.assertEqual(row["diff_summary"], "+10 -2")
            self.assertEqual(row["pr_url"], "https://github.com/o/r/pull/12")
            self.assertEqual(row["input_tokens"], 1234)
            self.assertEqual(row["open_questions"], 1)

        # GET /api/tasks/<id> retains full multi-KB columns
        code_d, _hd, raw_d = self._raw_get(f"/api/tasks/{task['id']}")
        self.assertEqual(code_d, 200)
        detail = json.loads(raw_d.decode("utf-8"))["task"]
        self.assertEqual(detail["prompt"], big_prompt)
        self.assertEqual(detail["plan_text"], big_plan)
        self.assertEqual(detail["plan_json"], big_plan_json)
        self.assertEqual(detail["summary_json"], big_summary_json)

    # ------------------------------------------------------------------
    # 6. Cached + parallel backends.all_statuses() & invalidation
    # ------------------------------------------------------------------

    def test_backends_status_cache_parallel_and_invalidation(self) -> None:
        """BackendRegistry.all_statuses() runs backends in parallel, caches for TTL, and invalidates on ?refresh=1 or auth updates."""
        reg = BackendRegistry(status_ttl_seconds=60.0)
        b1 = _StubBackend("agy", delay=0.18)
        b2 = _StubBackend("claude", delay=0.18)
        b3 = _StubBackend("codex", delay=0.18)
        reg._map = {"agy": b1, "claude": b2, "codex": b3}

        t0 = time.monotonic()
        first = reg.all_statuses()
        elapsed = time.monotonic() - t0
        self.assertEqual([x["id"] for x in first], ["agy", "claude", "codex"])
        self.assertLess(elapsed, 0.45, f"Expected parallel execution (~0.18s), took {elapsed:.2f}s")
        self.assertEqual((b1.status_calls, b2.status_calls, b3.status_calls), (1, 1, 1))

        # Cached hit does NOT invoke status() again
        second = reg.all_statuses()
        self.assertEqual(second, first)
        self.assertEqual((b1.status_calls, b2.status_calls, b3.status_calls), (1, 1, 1))

        # API ?refresh=1 bypasses cache; /api/backends/agy/api-key invalidates cache
        self.backends.invalidate_status_cache()
        c1 = self.stub_agy.status_calls
        self._raw_get("/api/backends")
        self._raw_get("/api/bootstrap")
        self.assertEqual(self.stub_agy.status_calls, c1 + 1, "Second call should hit 60s status cache")
        self._raw_get("/api/backends?refresh=1")
        self.assertEqual(self.stub_agy.status_calls, c1 + 2, "?refresh=1 must force status refresh")

        with mock.patch.object(self.backends.agy, "configure_api_key", return_value={"ok": True}):
            st_code, _ = self._post_json("/api/backends/agy/api-key", {"api_key": "fake-key-test"})
            self.assertEqual(st_code, 200)
        self._raw_get("/api/backends")
        self.assertEqual(self.stub_agy.status_calls, c1 + 3, "API key update must invalidate backend status cache")

    # ------------------------------------------------------------------
    # 7. SSE reliability, cap, replay truncation, queue overflow & clean shutdown
    # ------------------------------------------------------------------

    def test_sse_reliability_cap_resync_and_clean_shutdown(self) -> None:
        """SSE enforces Connection: close, connection cap (503), Last-Event-ID truncation resync, queue overflow resync, and clean shutdown sentinel."""
        # 1. EventQueue non-droppable eviction emits server.resync
        eq = EventQueue(maxsize=2)
        eq.put_nowait({"seq": 1, "kind": "task.updated", "payload": {}})
        eq.put_nowait({"seq": 2, "kind": "task.updated", "payload": {}})
        eq.put_nowait({"seq": 3, "kind": "task.updated", "payload": {}})
        self.assertEqual(eq.evicted_non_droppable, 1)
        first_ev = eq.get(timeout=1.0)
        assert first_ev is not None
        self.assertEqual(first_ev["kind"], "server.resync")
        self.assertEqual(first_ev["payload"]["reason"], "queue_overflow")
        # None shutdown sentinel returns None cleanly
        eq.put_nowait(None)
        drained = [eq.get(timeout=1.0), eq.get(timeout=1.0), eq.get(timeout=1.0)]
        self.assertIsNone(drained[-1])

        # 2. Last-Event-ID replay truncation (>200 newer events in DB) emits server.resync
        for i in range(205):
            self.db.emit("task.updated", {"n": i}, persist=True)

        s = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        try:
            s.sendall(
                b"GET /api/events HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Last-Event-ID: 1\r\n\r\n"
            )
            buf = b""
            deadline = time.monotonic() + 5.0
            while b"event: server.resync" not in buf and time.monotonic() < deadline:
                chunk = s.recv(8192)
                if not chunk:
                    break
                buf += chunk
            text = buf.decode("utf-8", errors="replace")
            self.assertIn("connection: close", text.lower())
            self.assertIn("event: server.resync", text)
            self.assertIn("replay_truncated", text)
        finally:
            s.close()
        # Wake the closed SSE handler so it immediately detects EOF and releases its slot
        deadline = time.monotonic() + 2.0
        while self.app._sse_count > 0 and time.monotonic() < deadline:
            self.db.emit("stream.delta", {"delta": "."}, persist=False)
            time.sleep(0.02)
        self.assertEqual(self.app._sse_count, 0)

        # 3. Concurrent SSE connection cap returns 503 when saturated and releases slots on disconnect
        orig_max = self.app._sse_max
        self.app._sse_max = 2
        conns: list[socket.socket] = []
        try:
            for _ in range(2):
                c = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
                conns.append(c)
                c.sendall(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                header_data = c.recv(2048)
                self.assertIn(b"200 OK", header_data)
            code_cap, hdrs_cap, _ = self._raw_get("/api/events")
            self.assertEqual(code_cap, 503)
            self.assertEqual(hdrs_cap.get("retry-after"), "5")
        finally:
            for c in conns:
                c.close()
            self.app._sse_max = orig_max

        # 4. Dedicated server clean shutdown pushes None sentinel so active SSE loop exits immediately without DB error
        tmp2 = Path(tempfile.mkdtemp(prefix="wb-sse-sd-"))
        db2 = Database(tmp2 / "wb.db")
        b2 = BackendRegistry()
        b2._map = {"agy": _StubBackend("agy")}
        r2 = TaskRunner(db2, b2, tmp2, ci_poll_interval=60.0)
        app2 = WorkbenchApp(db=db2, backends=b2, runner=r2, static_dir=self.static_dir, data_dir=tmp2, warmup_stt=False)
        srv2 = WorkbenchServer(app2, host="127.0.0.1", port=0)
        srv2.start()
        s_sd = socket.create_connection(("127.0.0.1", srv2.port), timeout=5)
        try:
            s_sd.sendall(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            hello_buf = b""
            dl_hello = time.monotonic() + 3.0
            while b"server.hello" not in hello_buf and time.monotonic() < dl_hello:
                part = s_sd.recv(4096)
                if not part:
                    break
                hello_buf += part
            self.assertIn(b"server.hello", hello_buf)
            t0 = time.monotonic()
            srv2.stop()
            # Server closed stream promptly via None sentinel
            s_sd.settimeout(2.0)
            tail = s_sd.recv(1024)
            self.assertEqual(tail, b"")
            self.assertLess(time.monotonic() - t0, 5.0)
        finally:
            s_sd.close()

    # ------------------------------------------------------------------
    # 8. Insights, Quotas, Mixed-Backend Accounting, Async Summarize-All & Hardened Diff
    # ------------------------------------------------------------------

    def test_insights_indexes_projection_caching_quotas_and_accounting(self) -> None:
        """Verifies analytics indexes, scalar projection, TTL+invalidation cache, single-flight+SWR quotas, codex tail/expired, mixed-backend cost, median, summarize-all 202, and diff bounds."""
        # 1. Indexes exist in SQLite schema
        idx_names = {
            r["name"]
            for r in self.db.query_all("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        self.assertIn("idx_tasks_created", idx_names)
        self.assertIn("idx_ask_threads_created", idx_names)

        # 2. list_tasks_for_analytics omits multi-KB columns
        repo = _init_repo(self.tmp / "ins-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="ins-demo", verify_cmd="", ship_mode="manual")
        t1 = self.db.create_task(project_id=proj["id"], title="Mixed task", prompt="HUGE_" * 500, backend="claude", model="sonnet")
        self.db.update_task(t1["id"], {"plan_text": "PLAN_" * 500, "summary_json": '{"headline":"ok"}'})
        arows = self.db.list_tasks_for_analytics(project_id=proj["id"])
        self.assertEqual(len(arows), 1)
        for heavy in ("prompt", "plan_text", "plan_json", "summary_json"):
            self.assertNotIn(heavy, arows[0])

        # 3. Mixed-backend accounting: Claude turn ($0.05 reported) + agy turn (1M uncached input @ $2.00/M = $2.00) -> $2.05 total!
        self.runner._record_usage(
            t1["id"],
            TurnResult(ok=True, usage=TokenUsage(input_tokens=10_000, output_tokens=1_000, cost_usd=0.05)),
            backend="claude",
            model="sonnet",
        )
        self.runner._record_usage(
            t1["id"],
            TurnResult(ok=True, usage=TokenUsage(input_tokens=1_000_000, cache_read_tokens=500_000, output_tokens=0, cost_usd=0.0)),
            backend="agy",
            model="gemini-4-neon-high",
        )
        # Expected agy turn cost: 1M * $2.00 + 0.5M * $0.20 = $2.10 -> combined = $2.15
        t1_fresh = self.db.get_task(t1["id"])
        assert t1_fresh is not None
        self.assertAlmostEqual(t1_fresh["cost_usd"], 2.15, places=3)

        # 4. Median uses statistics.median (even count averages middle two) & sprints[].input_tokens aligns with total_prompt
        self.db.update_task(t1["id"], {"status": "shipped", "active_seconds": 10.0, "active_since": "", "backend": "agy"})
        t2 = self.db.create_task(project_id=proj["id"], title="T2", prompt="p", backend="agy", model="gemini-4-neon-high")
        self.db.update_task(t2["id"], {"status": "shipped", "active_seconds": 20.0, "active_since": ""})
        t3 = self.db.create_task(project_id=proj["id"], title="T3", prompt="p", backend="agy", model="gemini-4-neon-high")
        self.db.update_task(t3["id"], {"status": "shipped", "active_seconds": 30.0, "active_since": ""})
        t4 = self.db.create_task(project_id=proj["id"], title="T4", prompt="p", backend="agy", model="gemini-4-neon-high")
        self.db.update_task(t4["id"], {"status": "shipped", "active_seconds": 100.0, "active_since": ""})

        # Verify get_analytics() caches within 15s and invalidates on DB mutation
        ins_svc = insights_mod.InsightsService(self.db, self.backends, quota_ttl_seconds=0.15, analytics_ttl_seconds=15.0)
        with mock.patch.object(self.db, "list_tasks_for_analytics", wraps=self.db.list_tasks_for_analytics) as spy_list:
            an1 = ins_svc.get_analytics(project_id=proj["id"])
            an2 = ins_svc.get_analytics(project_id=proj["id"])
            self.assertEqual(spy_list.call_count, 1, "Second get_analytics call with unchanged DB must hit cache")
            self.assertAlmostEqual(an1["summary"]["median_duration_seconds"], 25.0, places=1)
            self.assertAlmostEqual(an1["summary"]["estimated_cost_usd"], 2.15, places=2)
            sprint_t1 = [s for s in an1["sprints"] if s["id"] == t1["id"]][0]
            # agy total_prompt = uncached (1,010,000) + cache_read (500,000) = 1,510,000
            self.assertEqual(sprint_t1["input_tokens"], 1_510_000)
            self.assertEqual(an2["summary"]["total_runs"], 4)

            # Mutating DB invalidates analytics cache immediately
            t5 = self.db.create_task(project_id=proj["id"], title="T5", prompt="p")
            an3 = ins_svc.get_analytics(project_id=proj["id"])
            self.assertEqual(spy_list.call_count, 2, "DB mutation must invalidate analytics cache")
            self.assertEqual(an3["summary"]["total_runs"], 5)
            self.db.delete_task(t5["id"])

        # 5. Single-flight coalescing + stale-while-revalidate on get_quotas()
        fetch_calls = {"n": 0}
        entered = threading.Event()
        release = threading.Event()

        def _slow_agy(_b: Any) -> dict[str, Any]:
            fetch_calls["n"] += 1
            entered.set()
            release.wait(timeout=3.0)
            return {"provider": "agy", "call": fetch_calls["n"], "groups": [], "error": ""}

        with (
            mock.patch.object(insights_mod, "_fetch_agy_quota", side_effect=_slow_agy),
            mock.patch.object(insights_mod, "_fetch_claude_quota", return_value={"provider": "claude", "accounts": []}),
            mock.patch.object(insights_mod, "_fetch_codex_quota", return_value={"provider": "codex", "buckets": []}),
        ):
            results: list[dict[str, Any]] = []
            threads = [threading.Thread(target=lambda: results.append(ins_svc.get_quotas())) for _ in range(5)]
            for th in threads:
                th.start()
            self.assertTrue(entered.wait(timeout=2.0))
            time.sleep(0.05)
            release.set()
            for th in threads:
                th.join(timeout=3.0)
            self.assertEqual(len(results), 5)
            self.assertEqual(fetch_calls["n"], 1, "5 concurrent cold get_quotas calls must coalesce into 1 fetch")

            # Wait past 0.15s TTL -> stale-while-revalidate serves stale immediately and refreshes in background once
            time.sleep(0.2)
            release.clear()
            entered.clear()
            t_swr = time.monotonic()
            swr_res = ins_svc.get_quotas()
            self.assertLess(time.monotonic() - t_swr, 0.1, "SWR must return stale payload immediately without blocking")
            self.assertEqual(swr_res["agy"]["call"], 1)
            self.assertTrue(entered.wait(timeout=2.0), "SWR must trigger background refresh")
            release.set()
            deadline = time.monotonic() + 2.0
            while ins_svc.get_quotas()["agy"]["call"] == 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(ins_svc.get_quotas()["agy"]["call"], 2)

        # 6. _fetch_agy_quota passes agy._env() (in-memory GEMINI_API_KEY)
        agy_real = AgyBackend()
        agy_real._api_key = "in-memory-gemini-key-xyz"
        seen_env: dict[str, str] = {}

        def _fake_agy_usage(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            seen_env.update(kw.get("env") or {})
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"command": {"data": {"groups": []}}}), stderr="")

        reg_agy = BackendRegistry()
        reg_agy.agy = agy_real
        with (
            mock.patch.object(agy_real, "binary", return_value="/usr/bin/agy"),
            mock.patch.object(agy_real, "status", return_value={"installed": True, "authenticated": True, "auth_detail": "api"}),
            mock.patch.object(insights_mod.subprocess, "run", side_effect=_fake_agy_usage),
        ):
            insights_mod._fetch_agy_quota(reg_agy)
        self.assertEqual(seen_env.get("GEMINI_API_KEY"), "in-memory-gemini-key-xyz")

        # 7. _fetch_codex_quota: corrupt JSON lines, >256KB tail-read, expired resets_at zeroed & flagged
        fake_home = self.tmp / "codex-home"
        sess_dir = fake_home / ".codex" / "sessions"
        sess_dir.mkdir(parents=True)
        big_jsonl = sess_dir / "session.jsonl"
        past_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()
        future_ts = (datetime.now(timezone.utc) + timedelta(hours=4)).timestamp()
        padding = ("{\"type\":\"noise\",\"pad\":\"" + ("x" * 200) + "\"}\n") * 2000  # >400 KB
        corrupt_line = "{corrupt rate_limits json\n"
        valid_line = json.dumps(
            {
                "timestamp": "2026-12-29T00:00:00Z",
                "payload": {
                    "rate_limits": {
                        "primary": {"used_percent": 82.0, "resets_at": past_ts},
                        "secondary": {"used_percent": 35.0, "resets_at": future_ts},
                    }
                },
            }
        ) + "\n"
        big_jsonl.write_text(padding + valid_line + corrupt_line)
        self.assertGreater(big_jsonl.stat().st_size, 300_000)

        with (
            mock.patch.object(insights_mod.Path, "home", return_value=fake_home),
            mock.patch.object(self.backends.codex, "status", return_value={"installed": True, "authenticated": True, "auth_detail": "ok"}),
        ):
            cq = insights_mod._fetch_codex_quota(self.backends)
        self.assertEqual(cq["error"], "")
        by_win = {b["window"]: b for b in cq["buckets"]}
        self.assertTrue(by_win["5h"]["expired"])
        self.assertEqual(by_win["5h"]["used_pct"], 0.0)
        self.assertEqual(by_win["5h"]["remaining_pct"], 100.0)
        self.assertFalse(by_win["weekly"]["expired"])
        self.assertEqual(by_win["weekly"]["used_pct"], 35.0)
        self.assertEqual(by_win["weekly"]["remaining_pct"], 65.0)

        # 8. POST /api/tasks/summarize-all dispatches asynchronously on _ops_pool with 202 Accepted
        sum_threads: list[str] = []
        sum_done = threading.Event()
        sum_gate = threading.Event()

        def _fake_sum(tid: str, force: bool = False) -> dict[str, Any]:
            sum_threads.append(threading.current_thread().name)
            sum_gate.wait(timeout=3.0)
            sum_done.set()
            return {"ok": True}

        with mock.patch.object(self.runner, "summarize_task_sync", side_effect=_fake_sum):
            t_call = time.monotonic()
            s_code, s_body = self._post_json("/api/tasks/summarize-all", {"force": False})
            self.assertLess(time.monotonic() - t_call, 0.5, "summarize-all must return 202 immediately without blocking")
            self.assertEqual(s_code, 202)
            self.assertTrue(s_body["ok"])
            self.assertGreaterEqual(s_body["queued"], 1)
            sum_gate.set()
            self.assertTrue(sum_done.wait(timeout=3.0))
        self.assertTrue(any(name.startswith("wb-ops") for name in sum_threads))

        # 9. _commit_range_diff bounds diff to 256KB and rejects flag-like refs
        diff_repo = _init_repo(self.tmp / "diff-bound-repo")
        base_sha = subprocess.run(["git", "-C", str(diff_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        (diff_repo / "huge.txt").write_text(("LINE_OF_DATA_0123456789\n") * 20000)  # ~480 KB
        subprocess.run(["git", "-C", str(diff_repo), "add", "huge.txt"], check=True)
        subprocess.run(["git", "-C", str(diff_repo), "commit", "-m", "huge", "--no-gpg-sign"], check=True, capture_output=True)
        head_sha = subprocess.run(["git", "-C", str(diff_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        bounded = _commit_range_diff(diff_repo, base_sha, head_sha)
        self.assertTrue(bounded["truncated"])
        self.assertLessEqual(len(bounded["diff"].encode("utf-8")), 256 * 1024)
        self.assertEqual(_commit_range_diff(diff_repo, "--evil", head_sha)["diff"], "")

    # ------------------------------------------------------------------
    # 9. Quick Ask hardening
    # ------------------------------------------------------------------

    def test_quick_ask_hardening_races_model_poisoning_and_to_sprint(self) -> None:
        """Verifies stop_ask KeyError safety, follow-up generation handoff, 409 guards, no -low model poisoning, redaction, timeout no-retry, terminal tool states, and retry usage accumulation."""
        repo = _init_repo(self.tmp / "ask-hardening-repo")
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="ask-hardening",
            verify_cmd="",
            ship_mode="manual",
            default_backend="agy",
            default_model="gemini-4-neon-high",
        )

        # 1. stop_ask snapshots proc once (no KeyError even if proc is popped concurrently)
        class _PoppingHolder(dict):
            def get(self, key: str, default: Any = None) -> Any:
                val = super().get(key, default)
                self.pop(key, None)
                return val

        class _FakeProc:
            pid = 999999

            def poll(self) -> int | None:
                return 0  # already exited

        with self.runner._ask_lock:
            self.runner._ask_procs["ask_pop"] = _PoppingHolder({"proc": _FakeProc()})
            self.runner._ask_cancels["ask_pop"] = threading.Event()
        self.assertTrue(self.runner.stop_ask("ask_pop"))
        with self.runner._ask_lock:
            self.runner._ask_procs.pop("ask_pop", None)
            self.runner._ask_cancels.pop("ask_pop", None)

        # 2. Follow-up handoff: Turn 1 superseded by Turn 2 does NOT mark DB stopped or emit stale ask.done(stopped);
        #    also verifies -low init model does NOT poison ask_threads.model, terminal tool states, active_tool_idle_timeout_seconds, and usage accumulation across retries!
        turn1_started = threading.Event()
        seen_turn_kwargs: list[dict[str, Any]] = []
        call_idx = {"n": 0}

        class _RaceAskBackend(_StubBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                seen_turn_kwargs.append(dict(kwargs))
                call_idx["n"] += 1
                idx = call_idx["n"]
                on_event = kwargs.get("on_event")
                cancel_ev = kwargs.get("cancel_event")
                if idx == 1:
                    # Turn 1: emit downgraded -low model in init, then wait for cancellation from Turn 2
                    if on_event:
                        on_event({"type": "init", "session_id": "sid-1", "model": "gemini-4-neon-low"})
                    turn1_started.set()
                    if cancel_ev:
                        cancel_ev.wait(timeout=5.0)
                    return TurnResult(ok=False, error="Stopped by user")
                if idx == 2:
                    # Turn 2 Attempt 1: transient failure with partial usage
                    if on_event:
                        on_event({"type": "init", "session_id": "sid-1", "model": "gemini-4-neon-low"})
                    return TurnResult(
                        ok=False,
                        session_id="sid-1",
                        error="HTTP 503 service unavailable",
                        usage=TokenUsage(input_tokens=1000, output_tokens=200),
                    )
                # Turn 2 Attempt 2: succeeds with COMPLETED & FAILED tool states + more usage
                if on_event:
                    on_event({"type": "tool", "name": "read_file", "state": "ACTIVE", "parameters": {"Path": "a.py"}})
                    on_event({"type": "tool", "name": "read_file", "state": "COMPLETED", "parameters": {"Path": "a.py"}, "duration_seconds": 0.2})
                    on_event({"type": "tool", "name": "grep", "state": "ACTIVE", "parameters": {"Query": "foo"}})
                    on_event({"type": "tool", "name": "grep", "state": "FAILED", "parameters": {"Query": "foo"}, "duration_seconds": 0.1})
                return TurnResult(
                    ok=True,
                    session_id="sid-1",
                    text="Final answer on Turn 2.",
                    usage=TokenUsage(input_tokens=2000, output_tokens=300),
                )

        race_backend = _RaceAskBackend("agy", default_mod="gemini-4-neon-high")
        self.backends._map["agy"] = race_backend

        sse_q = EventQueue(maxsize=128)
        self.db.subscribe(sse_q)
        try:
            code1, resp1 = self._post_json("/api/ask", {"project_id": proj["id"], "question": "First question"})
            self.assertEqual(code1, 201)
            aid = resp1["ask"]["id"]
            self.assertTrue(turn1_started.wait(timeout=3.0))

            # Guard: POST /api/ask/<id>/to-sprint returns 409 while status == 'running' (without force=True)
            code_409, body_409 = self._post_json(f"/api/ask/{aid}/to-sprint", {})
            self.assertEqual(code_409, 409)
            self.assertIn("running", body_409["error"].lower())

            # Follow-up supersedes Turn 1 cleanly
            code2, resp2 = self._post_json("/api/ask", {"thread_id": aid, "question": "Follow-up question"})
            self.assertEqual(code2, 200)
            self.assertEqual(resp2["ask"]["status"], "running")

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = self.db.get_ask_thread(aid, include_messages=True)
                if cur and cur["status"] == "done":
                    break
                time.sleep(0.02)

            final_thread = self.db.get_ask_thread(aid, include_messages=True)
            assert final_thread is not None
            self.assertEqual(final_thread["status"], "done")
            # Explicit model must NOT have been poisoned to -low
            self.assertEqual(final_thread["model"], "gemini-4-neon-high")
            # Token usage accumulated across BOTH retry attempts (1000+2000=3000, 200+300=500)
            self.assertEqual(final_thread["input_tokens"], 3000)
            self.assertEqual(final_thread["output_tokens"], 500)
            asst_msgs = [m for m in final_thread["messages"] if m["role"] == "assistant"]
            self.assertEqual(len(asst_msgs), 1)
            self.assertEqual(asst_msgs[0]["input_tokens"], 3000)
            self.assertEqual(asst_msgs[0]["output_tokens"], 500)
            self.assertGreater(asst_msgs[0]["cost_usd"], 0.0)
            # Terminal tool states (COMPLETED, FAILED) deduplicated in-place (2 entries, not 4!)
            self.assertEqual(len(asst_msgs[0]["tools"]), 2)
            # active_tool_idle_timeout_seconds <= ASK_TIMEOUT_SECONDS passed explicitly
            self.assertLessEqual(seen_turn_kwargs[0]["active_tool_idle_timeout_seconds"], ASK_TIMEOUT_SECONDS)

            # Drain SSE queue: must NOT contain a stale ask.done(status='stopped') from superseded Turn 1!
            done_statuses: list[str] = []
            while True:
                try:
                    ev = sse_q.get(timeout=0.05)
                except queue.Empty:
                    break
                if ev and ev.get("kind") == "ask.done" and ev.get("payload", {}).get("thread_id") == aid:
                    done_statuses.append(ev["payload"]["status"])
            self.assertEqual(done_statuses, ["done"], f"Superseded Turn 1 must not emit stale stopped event: {done_statuses}")

            # to-sprint preserves full gemini-4-neon-high model (not -low)
            with mock.patch.object(self.runner, "enqueue"):
                code_sp, body_sp = self._post_json(f"/api/ask/{aid}/to-sprint", {})
            self.assertEqual(code_sp, 201)
            self.assertEqual(body_sp["task"]["model"], "gemini-4-neon-high")
        finally:
            self.db.unsubscribe(sse_q)

        # 3. POST /api/ask/<id>/to-sprint with force=True succeeds even when running
        t_run = self.db.create_ask_thread(project_id=proj["id"], question="Still running", model="gemini-4-neon-high")
        with mock.patch.object(self.runner, "enqueue"):
            code_f, _ = self._post_json(f"/api/ask/{t_run['id']}/to-sprint", {"force": True})
        self.assertEqual(code_f, 201)

        # 4. POST /api/ask returns 409 when start_ask returns False
        with mock.patch.object(self.runner, "start_ask", return_value=False):
            code_busy, _ = self._post_json("/api/ask", {"thread_id": t_run["id"], "question": "busy?"})
        self.assertEqual(code_busy, 409)

        # 5. Hard ASK_TIMEOUT_SECONDS error does NOT retry a second 600s turn
        timeout_calls = {"n": 0}

        class _TimeoutAskBackend(_StubBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                timeout_calls["n"] += 1
                return TurnResult(ok=False, error="Timed out after 600s", duration_seconds=600.0)

        self.backends._map["agy"] = _TimeoutAskBackend("agy")
        t_to = self.db.create_ask_thread(project_id=proj["id"], question="Slow query", model="gemini-4-neon-high")
        self.assertTrue(self.runner.start_ask(t_to["id"], "Slow query"))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.db.get_ask_thread(t_to["id"], include_messages=False)["status"] == "error":
                break
            time.sleep(0.02)
        self.assertEqual(timeout_calls["n"], 1, "Must NOT retry a second full 600s turn after hitting ASK_TIMEOUT_SECONDS")

        # 6. Pre-cancelled cancel_ev at start of _run_ask_safe does not call backend
        pre_cancel_calls = {"n": 0}

        class _NeverCallBackend(_StubBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                pre_cancel_calls["n"] += 1
                return TurnResult(ok=True, text="nope")

        self.backends._map["agy"] = _NeverCallBackend("agy")
        t_pc = self.db.create_ask_thread(project_id=proj["id"], question="Cancel before start")
        ev_pc = threading.Event()
        ev_pc.set()
        with self.runner._ask_lock:
            self.runner._ask_gen[t_pc["id"]] = 1
            self.runner._ask_active.add(t_pc["id"])
            self.runner._ask_cancels[t_pc["id"]] = ev_pc
        self.runner._run_ask_safe(t_pc["id"], "Cancel before start", False, "", "2026-12-29T00:00:00Z", ev_pc, {}, 1)
        self.assertEqual(pre_cancel_calls["n"], 0)
        self.assertEqual(self.db.get_ask_thread(t_pc["id"], include_messages=False)["status"], "stopped")

        # 7. start_ask rolls back _ask_active on RuntimeError from _ask_pool.submit
        t_rb = self.db.create_ask_thread(project_id=proj["id"], question="Pool closed")
        with mock.patch.object(self.runner._ask_pool, "submit", side_effect=RuntimeError("shutdown")):
            self.assertFalse(self.runner.start_ask(t_rb["id"], "Pool closed"))
        self.assertNotIn(t_rb["id"], self.runner._ask_active)

        # 8. build_sprint_from_ask_thread redacts secrets & formats actual max_context_chars
        secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
        title_r, prompt_r = build_sprint_from_ask_thread(
            {
                "title": "Fix auth",
                "messages": [
                    {"role": "user", "content": f"Token is {secret_tok} " + ("word " * 300)},
                    {"role": "assistant", "content": "Done " + ("detail " * 300)},
                ],
            },
            instructions=f"Use API_KEY={secret_tok} safely",
            max_context_chars=1200,
        )
        self.assertNotIn(secret_tok, title_r)
        self.assertNotIn(secret_tok, prompt_r)
        self.assertIn("1,200-character limit", prompt_r)
        self.assertNotIn("32,000-character limit", prompt_r)

    # ------------------------------------------------------------------
    # 10. Voice Transcription oMLX/Parakeet v3 hardening
    # ------------------------------------------------------------------

    def test_voice_stt_hardening_locks_polling_wav_unicode_budget_and_multipart(self) -> None:
        """Covers canonical bounded model locks, 202/409 polling, 400 retry gating, strict WAV fast-path, Unicode merge, wall-clock budget, multi-reload, /health auth, status fallback, and binary multipart fields."""
        # 1. Canonical model locks + bounded size
        l1 = transcribe_mod._get_model_lock("http://127.0.0.1:8000", "parakeet-v3")
        l2 = transcribe_mod._get_model_lock("http://127.0.0.1:8000/", "parakeet-tdt-0.6b-v3")
        l3 = transcribe_mod._get_model_lock("http://127.0.0.1:8000", "mlx-community/parakeet-tdt-0.6b-v3")
        self.assertIs(l1, l2)
        self.assertIs(l2, l3)
        for i in range(120):
            transcribe_mod._get_model_lock("http://127.0.0.1:8000", f"random-model-{i}")
        self.assertLessEqual(len(transcribe_mod._MODEL_LOCKS), transcribe_mod._MAX_MODEL_LOCKS)

        # 2. _should_auto_load_and_retry: HTTP 400 only retries when detail indicates missing/unloaded model
        self.assertFalse(transcribe_mod._should_auto_load_and_retry(400, "Corrupt audio chunk"))
        self.assertFalse(transcribe_mod._should_auto_load_and_retry(400, ""))
        self.assertTrue(transcribe_mod._should_auto_load_and_retry(400, "Model parakeet-v3 is not loaded"))
        self.assertTrue(transcribe_mod._should_auto_load_and_retry(404, ""))
        self.assertTrue(transcribe_mod._should_auto_load_and_retry(503, ""))

        # 3. prepare_audio_for_omlx only skips ffmpeg for 16 kHz mono 16-bit PCM WAV
        wav_16k_mono = _make_pcm_wav(sample_rate=16000, channels=1, sample_width=2)
        wav_48k_mono = _make_pcm_wav(sample_rate=48000, channels=1, sample_width=2)
        wav_16k_stereo = _make_pcm_wav(sample_rate=16000, channels=2, sample_width=2)
        wav_24bit = _make_pcm_wav(sample_rate=16000, channels=1, sample_width=3)

        with mock.patch.object(transcribe_mod, "transcode_to_wav", side_effect=AssertionError("16kHz mono PCM16 must skip ffmpeg")):
            out_b, _, _ = transcribe_mod.prepare_audio_for_omlx(wav_16k_mono, mime="audio/wav")
            self.assertEqual(out_b, wav_16k_mono)

        for bad_wav in (wav_48k_mono, wav_16k_stereo, wav_24bit):
            with (
                mock.patch.object(transcribe_mod, "find_ffmpeg", return_value="/usr/bin/ffmpeg"),
                mock.patch.object(transcribe_mod, "transcode_to_wav", return_value=wav_16k_mono) as mock_tc,
            ):
                out_b, _, _ = transcribe_mod.prepare_audio_for_omlx(bad_wav, mime="audio/wav")
                self.assertEqual(out_b, wav_16k_mono)
                mock_tc.assert_called_once()

        # 4. merge_chunk_transcripts preserves Unicode words (été/ça) and anchors without deleting symbols
        self.assertEqual(
            transcribe_mod.merge_chunk_transcripts(["Cet été à Paris", "été à Paris il fait beau"]),
            "Cet été à Paris il fait beau",
        )
        self.assertEqual(
            transcribe_mod.merge_chunk_transcripts(["C'est vraiment ça", "vraiment ça fonctionne"]),
            "C'est vraiment ça fonctionne",
        )
        self.assertEqual(
            transcribe_mod.merge_chunk_transcripts(["Total is five", "€ five hundred"]),
            "Total is five € five hundred",
        )
        self.assertEqual(
            transcribe_mod.merge_chunk_transcripts(["Hello world", "world — next item"]),
            "Hello world — next item",
        )

        # 5. parse_multipart_upload cleanly decodes binary-typed text fields
        boundary = "b-test-123"
        mp_raw = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="a.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8") + wav_16k_mono + (
            f"\r\n--{boundary}\r\n"
            'Content-Disposition: form-data; name="model"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
            "parakeet-v3\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="language"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
            "fr\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        a_bytes, _, _, mp_model, mp_lang = transcribe_mod.parse_multipart_upload(
            f"multipart/form-data; boundary={boundary}", mp_raw
        )
        self.assertEqual(a_bytes, wav_16k_mono)
        self.assertEqual(mp_model, "parakeet-v3")
        self.assertEqual(mp_lang, "fr")

        # 6. _find_low_energy_split_sample strided scan locates quiet trough accurately
        sr = 16000
        loud = [10000] * (sr * 2)
        quiet = [0] * (sr // 2)  # 0.5s silence centered at 2.25s = sample 36000
        arr = transcribe_mod.array.array("h", loud + quiet + loud)
        split_at = transcribe_mod._find_low_energy_split_sample(arr, sr, sr * 4, sr)
        self.assertGreaterEqual(split_at, sr * 2)
        self.assertLessEqual(split_at, sr * 2 + sr // 2)

        # 7. ensure_stt_model_loaded polls on 202/409 until loaded=True; check_transcribe_status sends Authorization to /health
        #    and does NOT fall back to ready on 401/403/500!
        state: dict[str, Any] = {
            "health_auth": "",
            "status_code": 200,
            "loaded": False,
            "load_code": 202,
            "status_polls": 0,
            "transcribe_calls": 0,
            "fail_on_chunks": set(),
            "chunk_delay": 0.0,
        }

        class _MockOmlx(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/health":
                    state["health_auth"] = self.headers.get("Authorization") or ""
                    body = b'{"status":"healthy"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path in ("/v1/models/status", "/v1/models"):
                    code = state["status_code"]
                    if code != 200:
                        self.send_response(code)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    state["status_polls"] += 1
                    if state["status_polls"] >= 3:
                        state["loaded"] = True
                    body = json.dumps(
                        {"models": [{"id": "parakeet-tdt-0.6b-v3", "loaded": state["loaded"], "is_loading": not state["loaded"]}]}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                if self.path.endswith("/load"):
                    self.send_response(state["load_code"])
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if self.path == "/v1/audio/transcriptions":
                    if state["chunk_delay"] > 0:
                        time.sleep(state["chunk_delay"])
                    state["transcribe_calls"] += 1
                    cnum = state["transcribe_calls"]
                    if cnum in state["fail_on_chunks"]:
                        body = b'{"detail":"model not loaded"}'
                        self.send_response(503)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    body = json.dumps({"text": f"chunk{cnum}"}).encode("utf-8")
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return
                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockOmlx)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        omlx_url = f"http://127.0.0.1:{port}"
        empty_home = self.tmp / "omlx-empty"
        empty_home.mkdir()

        # 7a. check_transcribe_status sends Authorization to /health and rejects 401/500 (never falsely claims ready)
        state["status_code"] = 401
        st_401 = transcribe_mod.check_transcribe_status(omlx_url=omlx_url, api_key="secret-xyz", omlx_home=empty_home)
        self.assertEqual(state["health_auth"], "Bearer secret-xyz")
        self.assertFalse(st_401["available"])
        self.assertEqual(st_401["state"], "unavailable")

        state["status_code"] = 500
        st_500 = transcribe_mod.check_transcribe_status(omlx_url=omlx_url, api_key="secret-xyz", omlx_home=empty_home)
        self.assertFalse(st_500["available"])
        self.assertEqual(st_500["state"], "unavailable")

        # Minimal server returning 404 on model status endpoints still falls back to ready
        state["status_code"] = 404
        st_404 = transcribe_mod.check_transcribe_status(omlx_url=omlx_url, api_key="secret-xyz", omlx_home=empty_home)
        self.assertTrue(st_404["available"])
        self.assertEqual(st_404["state"], "ready")

        # 7b. ensure_stt_model_loaded on HTTP 202 polls until loaded=True
        state["status_code"] = 200
        state["loaded"] = False
        state["status_polls"] = 0
        state["load_code"] = 202
        with mock.patch.object(transcribe_mod, "_LOAD_POLL_INTERVAL_SECONDS", 0.02):
            res_202 = transcribe_mod.ensure_stt_model_loaded(omlx_url=omlx_url, api_key="secret-xyz", omlx_home=empty_home, timeout=3.0)
        self.assertTrue(res_202["ok"])
        self.assertEqual(res_202["state"], "ready")
        self.assertTrue(state["loaded"])
        self.assertGreaterEqual(state["status_polls"], 3)

        # 7c. Multi-chunk clip allows up to 2+ mid-clip auto-reloads across chunks
        state["load_code"] = 200
        state["transcribe_calls"] = 0
        state["fail_on_chunks"] = {1, 3}  # Fail chunk 1 (retry succeeds on call 2) AND chunk 2 (retry succeeds on call 4)
        with mock.patch.object(transcribe_mod, "split_long_wav_chunks", return_value=[wav_16k_mono, wav_16k_mono]):
            res_multi = transcribe_mod.transcribe_audio(
                wav_16k_mono,
                mime="audio/wav",
                omlx_url=omlx_url,
                api_key="secret-xyz",
                omlx_home=empty_home,
                timeout=10.0,
            )
        self.assertTrue(res_multi["ok"])
        self.assertEqual(state["transcribe_calls"], 4)

        # 7d. Total wall-clock budget enforced across multi-chunk clips (raises 504)
        state["fail_on_chunks"] = set()
        state["transcribe_calls"] = 0
        state["chunk_delay"] = 0.15
        with mock.patch.object(transcribe_mod, "split_long_wav_chunks", return_value=[wav_16k_mono, wav_16k_mono, wav_16k_mono]):
            with self.assertRaises(transcribe_mod.TranscriptionError) as ctx:
                transcribe_mod.transcribe_audio(
                    wav_16k_mono,
                    mime="audio/wav",
                    omlx_url=omlx_url,
                    api_key="secret-xyz",
                    omlx_home=empty_home,
                    timeout=0.22,
                )
        self.assertEqual(ctx.exception.status_code, 504)


if __name__ == "__main__":
    unittest.main()
