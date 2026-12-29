"""Focused security & behavioral regression tests for Wave 3C + Wave 3B-1 review fixes."""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from workbench.server import git_ops as git_ops_mod
from workbench.server import insights as insights_mod
from workbench.server import transcribe as transcribe_mod
from workbench.server.api import WorkbenchApp, WorkbenchServer
from workbench.server.api_helpers import (
    _parse_ephemeral_env,
    _sanitize_disposition_filename,
    _sanitize_mime_for_serve,
    _validate_mime,
)
from workbench.server.backends import (
    AgentBackend,
    AgyBackend,
    BackendRegistry,
    CodexBackend,
    TurnResult,
    _clean_env,
    _extract_json_object,
)
from workbench.server.db import Database
from workbench.server.projects import (
    bootstrap_new_project,
    clone_and_onboard_github,
    detect_stack_and_commands,
    onboard_local_project,
)
from workbench.server.prompts import (
    _extract_learnings,
    _extract_needs_input,
    _extract_post_merge,
    _extract_raw_summary_block,
    _strip_control_blocks,
    derive_sprint_title_from_ask,
)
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


class _StubBackend(AgentBackend):
    def __init__(self, bid: str = "agy", *, authed: bool = True, delay: float = 0.0) -> None:
        self.id = bid
        self.label = f"Stub {bid}"
        self.authed = authed
        self.delay = delay
        self.status_calls = 0
        self.run_calls: list[dict[str, Any]] = []

    def binary(self) -> str | None:
        return "/usr/bin/true"

    def status(self) -> dict[str, Any]:
        self.status_calls += 1
        if self.delay > 0:
            time.sleep(self.delay)
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": self.authed,
            "version": "1.0-test",
            "auth_detail": "ok" if self.authed else "signed out",
            "binary": "/usr/bin/true",
            "models": [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}],
        }

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}]

    def run_turn(self, **kwargs: Any) -> TurnResult:
        self.run_calls.append(dict(kwargs))
        return TurnResult(ok=True, session_id="sid-1", text="Done.")


class Wave3CSecurityAndReviewFixesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-w3c-"))
        self.data_dir = self.tmp / "data"
        self.static_dir = Path(__file__).resolve().parent.parent / "web" / "dist"
        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry(status_ttl_seconds=60.0)
        self.stub_agy = _StubBackend("agy")
        self.stub_claude = _StubBackend("claude")
        self.stub_codex = _StubBackend("codex")
        self.backends._map["agy"] = self.stub_agy
        self.backends._map["claude"] = self.stub_claude
        self.backends._map["codex"] = self.stub_codex
        self.runner = TaskRunner(self.db, self.backends, self.data_dir)
        self.runner._recovery_backoff_seconds = 0.0
        self.app = WorkbenchApp(
            db=self.db,
            backends=self.backends,
            runner=self.runner,
            static_dir=self.static_dir,
            data_dir=self.data_dir,
            warmup_stt=False,
            max_sse_connections=2,
        )
        self.sock_dir = self.tmp / "sockdir"
        self.sock_path = self.sock_dir / "guest.sock"
        self.server = WorkbenchServer(self.app, host="127.0.0.1", port=0, unix_socket=self.sock_path)
        self.server.start()

    def tearDown(self) -> None:
        self.server.stop()

    def _raw_http(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        try:
            hdrs = dict(headers or {})
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
        finally:
            conn.close()

    def _post_json(
        self,
        path: str,
        payload: Any,
        *,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        st, rh, raw = self._raw_http("POST", path, body=json.dumps(payload).encode("utf-8"), headers=hdrs)
        return st, rh, json.loads(raw.decode("utf-8")) if raw else {}

    def _unix_request(self, raw_request: bytes) -> bytes:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5.0)
            s.connect(str(self.sock_path))
            s.sendall(raw_request)
            chunks: list[bytes] = []
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)

    # ------------------------------------------------------------------
    # Part 0: Surgical Wave 3B-1 Review Fixes (all 9)
    # ------------------------------------------------------------------

    def test_part0_1_sse_unicode_digit_no_permit_leak_and_503_releases_lock(self) -> None:
        """Non-ASCII digit Last-Event-ID (\\u00b2) must not leak SSE permits; 503 must not hold _sse_lock."""
        # 1. Connect with non-ASCII superscript digit '\u00b2' in query param (isdigit() True, int() ValueError)
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            req = (
                f"GET /api/events?last_event_id=%C2%B2 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8")
            s.sendall(req)
            data = b""
            deadline_r = time.monotonic() + 2.0
            while time.monotonic() < deadline_r and b"server.hello" not in data:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertIn(b"200 OK", data)
            self.assertIn(b"server.hello", data)

        # Emit an event to wake the closed SSE stream immediately so it unwinds without waiting 15s for ping
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and self.app._sse_count != 0:
            self.db.emit("test.wakeup", {}, persist=False)
            time.sleep(0.03)
        self.assertEqual(self.app._sse_count, 0, "SSE permit leaked after non-ASCII digit Last-Event-ID")

        # 2. 503 path releases _sse_lock BEFORE calling _send_bytes
        lock_free_during_503 = {"free": False}
        orig_send = self.server._handler_cls._send_bytes

        def _spy_send(handler_self: Any, *args: Any, **kwargs: Any) -> Any:
            if kwargs.get("status") == 503:
                acquired = self.app._sse_lock.acquire(blocking=False)
                if acquired:
                    lock_free_during_503["free"] = True
                    self.app._sse_lock.release()
            return orig_send(handler_self, *args, **kwargs)

        with self.app._sse_lock:
            self.app._sse_count = self.app._sse_max
        try:
            with mock.patch.object(self.server._handler_cls, "_send_bytes", _spy_send):
                st, _, _ = self._raw_http("GET", "/api/events")
            self.assertEqual(st, 503)
            self.assertTrue(lock_free_during_503["free"], "_sse_lock must be released before sending 503 response")
        finally:
            with self.app._sse_lock:
                self.app._sse_count = 0

    def test_part0_2_backend_status_singleflight_and_generation_guard(self) -> None:
        """BackendRegistry.all_statuses coalesces concurrent misses and rejects stale writes across invalidation."""
        reg = BackendRegistry(status_ttl_seconds=60.0)
        gate = threading.Event()
        entered = threading.Event()
        calls = {"n": 0}
        authed_state = {"val": False}

        class _GateBackend(_StubBackend):
            def status(self) -> dict[str, Any]:
                calls["n"] += 1
                cur = authed_state["val"]
                if calls["n"] == 1:
                    entered.set()
                    gate.wait(timeout=3.0)
                return {
                    "id": self.id,
                    "label": self.label,
                    "installed": True,
                    "authenticated": cur,
                    "version": "1",
                    "auth_detail": "",
                    "binary": "/usr/bin/true",
                    "models": [],
                }

        b = _GateBackend("agy")
        reg._map = {"agy": b}

        # 1. Single-flight: 4 concurrent callers share one backend.status() call
        results: list[list[dict[str, Any]]] = []
        threads = [threading.Thread(target=lambda: results.append(reg.all_statuses())) for _ in range(4)]
        for t in threads:
            t.start()
        self.assertTrue(entered.wait(timeout=2.0))
        time.sleep(0.05)
        gate.set()
        for t in threads:
            t.join(timeout=3.0)
        self.assertEqual(len(results), 4)
        self.assertEqual(calls["n"], 1, "Concurrent cache misses must coalesce into a single status fetch")

        # 2. Stale-write guard: invalidate_status_cache() mid-flight blocks stale write
        reg.invalidate_status_cache()
        entered.clear()
        gate.clear()
        calls["n"] = 0
        authed_state["val"] = False

        stale_out: list[Any] = []
        t_stale = threading.Thread(target=lambda: stale_out.append(reg.all_statuses()))
        t_stale.start()
        self.assertTrue(entered.wait(timeout=2.0))
        # Auth changes while slow fetch #1 is still in flight
        authed_state["val"] = True
        reg.invalidate_status_cache()
        gate.set()
        t_stale.join(timeout=3.0)
        self.assertFalse(stale_out[0][0]["authenticated"])
        # Because generation bumped during flight, cache was NOT polluted with stale False
        fresh = reg.all_statuses()
        self.assertTrue(fresh[0]["authenticated"], "Stale in-flight fetch must not overwrite invalidated status cache")

    def test_part0_3_insights_force_refresh_and_thread_start_failure(self) -> None:
        """get_quotas(force_refresh=True) never returns unchanged stale cache; Thread.start failure clears inflight."""
        svc = InsightsService = insights_mod.InsightsService(self.db, self.backends, quota_ttl_seconds=0.05)
        seq = {"n": 0}

        def _fake_fetch() -> dict[str, Any]:
            seq["n"] += 1
            return {"fetched_at": f"t{seq['n']}", "agy": {}, "claude": {}, "codex": {}}

        svc._fetch_all_quotas = _fake_fetch  # type: ignore[method-assign]

        # Seed cache with stale t0
        with svc._lock:
            svc._quota_cache = (time.monotonic() - 10.0, {"fetched_at": "t0", "agy": {}, "claude": {}, "codex": {}})
            inflight_ev = threading.Event()
            svc._quota_inflight = inflight_ev

        # Simulate an inflight leader that fails without updating _quota_cache
        def _finish_failed_leader() -> None:
            time.sleep(0.05)
            with svc._lock:
                svc._quota_inflight = None
            inflight_ev.set()

        threading.Thread(target=_finish_failed_leader, daemon=True).start()
        got = svc.get_quotas(force_refresh=True)
        self.assertEqual(got["fetched_at"], "t1", "force_refresh=True must fetch fresh when inflight did not update cache")

        # Thread.start failure during SWR cleans up _quota_inflight and signals event
        with svc._lock:
            svc._quota_cache = (time.monotonic() - 10.0, {"fetched_at": "stale-swr", "agy": {}, "claude": {}, "codex": {}})
        with mock.patch("threading.Thread.start", side_effect=RuntimeError("cannot start thread")):
            res_swr = svc.get_quotas(force_refresh=False)
        self.assertEqual(res_swr["fetched_at"], "stale-swr")
        self.assertIsNone(svc._quota_inflight, "_quota_inflight must be cleared when Thread.start raises")

    def test_part0_4_verify_commit_dirty_false_does_not_skip_dirty_worktree(self) -> None:
        """_verify_worktree_with_autofix(commit_dirty=False) must NOT match HEAD verify proof when worktree is dirty."""
        repo = _init_repo(self.tmp / "dirty-verify-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="dirty-verify", verify_cmd="echo ran-verify", ship_mode="manual")
        task = self.db.create_task(project_id=proj["id"], prompt="Test")

        from workbench.server.git_ops import get_head_tree_sha

        head_tree = get_head_tree_sha(repo)
        self.runner._record_verify_proof(proj["id"], head_tree, "echo ran-verify")

        # Dirty a tracked file without committing
        (repo / "README.md").write_text("# Modified uncommitted\n")

        shell_calls: list[str] = []

        def _fake_shell(*args: Any, **kwargs: Any) -> tuple[bool, str, int]:
            shell_calls.append(args[3])
            return True, "ok", 0

        with mock.patch.object(self.runner, "_run_shell_step", side_effect=_fake_shell):
            ok, err, interrupted = self.runner._verify_worktree_with_autofix(
                task_id=task["id"],
                project=proj,
                task=task,
                wt_dir=repo,
                verify_cmd="echo ran-verify",
                cancel_ev=threading.Event(),
                proc_holder={},
                commit_dirty=False,
            )
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertFalse(interrupted)
        self.assertEqual(len(shell_calls), 1, "Dirty worktree with commit_dirty=False must run verify_cmd, not reuse HEAD proof")

    def test_part0_5_quick_ask_busy_timeout_no_wedge_no_orphan_and_pool_error_reverts(self) -> None:
        """Busy timeout in start_ask rolls back follow-up message and lets Turn 1 finalize stopped; pool error reverts status."""
        repo = _init_repo(self.tmp / "ask-wedge-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="ask-wedge", verify_cmd="", ship_mode="manual")

        # 1. Busy timeout: Turn 1 stays blocked > 1.5s, follow-up gets 409, no orphaned user msg, and Turn 1 finalizes stopped
        turn1_started = threading.Event()
        allow_turn1_exit = threading.Event()

        class _SlowCancelAskBackend(_StubBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                turn1_started.set()
                allow_turn1_exit.wait(timeout=5.0)
                return TurnResult(ok=False, error="Stopped by user")

        self.backends._map["agy"] = _SlowCancelAskBackend("agy")
        st1, _, body1 = self._post_json("/api/ask", {"project_id": proj["id"], "question": "First slow question"})
        self.assertEqual(st1, 201)
        aid = body1["ask"]["id"]
        self.assertTrue(turn1_started.wait(timeout=2.0))

        # Follow-up hits 1.5s busy timeout -> 409
        st2, _, _ = self._post_json("/api/ask", {"thread_id": aid, "question": "Orphaned follow-up?"})
        self.assertEqual(st2, 409)

        # Follow-up user message must have been rolled back!
        cur_msgs = self.db.get_ask_thread(aid, include_messages=True)["messages"]
        self.assertEqual([m["content"] for m in cur_msgs], ["First slow question"])

        # Now let Turn 1 unwind -> status must transition to 'stopped', NOT remain wedged in 'running'
        allow_turn1_exit.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            t = self.db.get_ask_thread(aid, include_messages=False)
            if t and t["status"] != "running":
                break
            time.sleep(0.02)
        final_t = self.db.get_ask_thread(aid, include_messages=False)
        assert final_t is not None
        self.assertEqual(final_t["status"], "stopped", "Turn 1 must finalize status='stopped' after busy timeout")

        # 2. _ask_pool.submit RuntimeError reverts thread status out of 'running'
        t_pool = self.db.create_ask_thread(project_id=proj["id"], question="Pool fail test")
        with mock.patch.object(self.runner._ask_pool, "submit", side_effect=RuntimeError("executor shutdown")):
            started = self.runner.start_ask(t_pool["id"], "Pool fail test")
        self.assertFalse(started)
        t_after = self.db.get_ask_thread(t_pool["id"], include_messages=False)
        assert t_after is not None
        self.assertEqual(t_after["status"], "stopped")

    def test_part0_6_7_8_transcribe_auth_masking_plain400_and_deadline(self) -> None:
        """check_transcribe_status surfaces 401/500 even when model exists on disk; plain 400 preserved; deadline & 202 no-spin."""
        omlx_home = self.tmp / "omlx-home"
        model_dir = omlx_home / "models" / "parakeet-v3"
        model_dir.mkdir(parents=True)
        (model_dir / "config.json").write_text("{}")

        mode = {"status_code": 401, "load_code": 202, "load_calls": 0, "status_calls": 0}

        class _FakeOmlx(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/health":
                    body = b'{"status":"ok"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                mode["status_calls"] += 1
                code = mode["status_code"]
                body = b'{"error":"unauthorized"}' if code == 401 else b"internal error"
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                if length > 0:
                    self.rfile.read(length)
                if self.path == "/v1/audio/transcriptions":
                    body = b"Model parakeet-v3 is not loaded"
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.endswith("/load"):
                    mode["load_calls"] += 1
                    body = b'{"status":"loading"}'
                    self.send_response(mode["load_code"])
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOmlx)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            # Part 0 #6: 401 and 500 must NOT be masked as standby when model is on disk
            for err_code in (401, 500):
                mode["status_code"] = err_code
                st = transcribe_mod.check_transcribe_status(omlx_url=url, model="parakeet-v3", api_key="", omlx_home=omlx_home)
                self.assertFalse(st["available"], f"HTTP {err_code} must not report available=True")
                self.assertEqual(st["state"], "unavailable")

            # Part 0 #7: Plain-text HTTP 400 body preserved for _should_auto_load_and_retry
            ok, _, code, detail = transcribe_mod._post_transcription_once(
                url=url,
                model_name="parakeet-v3",
                language="",
                out_filename="clip.wav",
                out_mime="audio/wav",
                prepared_bytes=b"RIFF\x00\x00\x00\x00WAVE",
                secret="",
                timeout=3.0,
            )
            self.assertFalse(ok)
            self.assertEqual(code, 400)
            self.assertIn("not loaded", detail.lower())
            self.assertTrue(transcribe_mod._should_auto_load_and_retry(code, detail))

            # Part 0 #8a: status_endpoint_missing=True + 202 load does NOT spin until timeout
            mode["status_code"] = 404
            mode["load_code"] = 202
            t0 = time.monotonic()
            res = transcribe_mod.ensure_stt_model_loaded(
                model="parakeet-v3",
                omlx_url=url,
                api_key="",
                omlx_home=omlx_home,
                timeout=8.0,
            )
            elapsed = time.monotonic() - t0
            self.assertTrue(res["ok"])
            self.assertLess(elapsed, 1.5, f"202 load with status_endpoint_missing must not spin until timeout ({elapsed:.2f}s)")

            # Part 0 #8b: wall-clock deadline cuts off candidate loop when already expired
            mode["status_code"] = 404
            mode["load_code"] = 500
            mode["load_calls"] = 0
            orig_discover = transcribe_mod.discover_stt_model

            def _slow_discover(*args: Any, **kwargs: Any) -> dict[str, Any]:
                time.sleep(0.25)
                return orig_discover(*args, **kwargs)

            with mock.patch.object(transcribe_mod, "discover_stt_model", side_effect=_slow_discover):
                t0 = time.monotonic()
                res_to = transcribe_mod.ensure_stt_model_loaded(
                    model="parakeet-v3",
                    omlx_url=url,
                    api_key="",
                    omlx_home=omlx_home,
                    timeout=0.2,
                )
                elapsed_to = time.monotonic() - t0
            self.assertFalse(res_to["ok"])
            self.assertEqual(mode["load_calls"], 0, "Expired deadline must break before calling _try_load_model")
            self.assertLess(elapsed_to, 1.0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_part0_9_derive_sprint_title_redacts_before_truncation(self) -> None:
        """Secrets near the 80-char boundary must be redacted BEFORE truncation so no prefix leaks."""
        secret = "sk-ant-api03-SuperSecretTokenValue1234567890abcdef"
        prefix = "Update the billing webhook integration config with key "
        self.assertGreater(len(prefix), 50)
        self.assertLess(len(prefix) + len("[REDACTED_API_KEY]"), 80)
        title = derive_sprint_title_from_ask({"title": prefix + secret})
        self.assertNotIn("sk-ant-", title)
        self.assertNotIn("SuperSecret", title)
        self.assertIn("[REDACTED_API_KEY]", title)

        instr_title = derive_sprint_title_from_ask({}, instructions=prefix + secret)
        self.assertNotIn("sk-ant-", instr_title)
        self.assertIn("[REDACTED_API_KEY]", instr_title)

    # ------------------------------------------------------------------
    # Part 1: Attachment MIME Response Splitting / Stored XSS
    # ------------------------------------------------------------------

    def test_part1_attachment_mime_validation_and_header_injection_guard(self) -> None:
        """Upload rejects invalid/CRLF/parameterized MIME; serve falls back to application/octet-stream."""
        real_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        b64 = base64.b64encode(real_png).decode()

        for bad_mime in (
            "image/png\r\nX-Injected: evil",
            "image/png\nSet-Cookie: a=b",
            "text/html; charset=utf-8",
            "invalid-mime-no-slash",
            "image/png\x00",
            "",
        ):
            st, _, body = self._post_json(
                "/api/attachments",
                {"filename": "test.png", "mime": bad_mime, "data_base64": b64},
            )
            self.assertEqual(st, 400, f"Expected 400 for bad mime {bad_mime!r}, got {st}: {body}")

        # Direct DB row with corrupted/malicious mime serves safely as application/octet-stream attachment
        att = self.db.save_attachment(
            attachments_dir=self.app.attachments_dir,
            filename="legacy.bin",
            mime="image/png",
            data=real_png,
        )
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE attachments SET mime = ? WHERE id = ?",
                ("text/html\r\nX-Split: injected", att["id"]),
            )
        st, hdrs, raw = self._raw_http("GET", f"/api/attachments/{att['id']}")
        self.assertEqual(st, 200)
        self.assertEqual(raw, real_png)
        self.assertEqual(hdrs.get("content-type"), "application/octet-stream")
        self.assertNotIn("x-split", hdrs)
        self.assertTrue((hdrs.get("content-disposition") or "").startswith("attachment;"))
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")

        # Helper direct checks
        self.assertEqual(_validate_mime("Image/PNG"), "image/png")
        self.assertEqual(_sanitize_mime_for_serve("text/html\r\nEvil: 1"), "application/octet-stream")

    # ------------------------------------------------------------------
    # Part 2: Owner Trust Boundary, guest.sock, ephemeral_env & Strict CSRF
    # ------------------------------------------------------------------

    def test_part2_owner_trust_boundary_all_endpoints(self) -> None:
        """All privileged endpoints enforce _require_owner() for non-owner Tailscale guests."""
        repo = _init_repo(self.tmp / "owner-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="owner-demo", verify_cmd="echo ok", ship_mode="manual")
        self.db.set_setting("owner_logins", ["owner@example.com"])

        guest_hdr = {
            "Host": "box.tail1234.ts.net",
            "Tailscale-User-Login": "guest@example.com",
            "Origin": "https://box.tail1234.ts.net",
        }
        owner_hdr = {
            "Host": "box.tail1234.ts.net",
            "Tailscale-User-Login": "owner@example.com",
            "Origin": "https://box.tail1234.ts.net",
        }

        # GET /api/projects/scan
        st_scan_g, _, _ = self._raw_http("GET", "/api/projects/scan", headers=guest_hdr)
        self.assertEqual(st_scan_g, 403)
        st_scan_o, _, _ = self._raw_http("GET", "/api/projects/scan", headers=owner_hdr)
        self.assertEqual(st_scan_o, 200)

        # POST /api/projects/bootstrap, /release, /agy/login/start, /agy/login/code
        self.assertEqual(self._post_json("/api/projects/bootstrap", {"name": "g-app", "description": "x"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._post_json(f"/api/projects/{proj['id']}/release", {}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._post_json("/api/backends/agy/login/start", {}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._post_json("/api/backends/agy/login/code", {"code": "123"}, headers=guest_hdr)[0], 403)

        # PATCH /api/projects/<id> privileged fields all blocked for guest
        for field_name, val in (
            ("ship_mode", "auto_merge"),
            ("release_branch", "main"),
            ("release_mode", "auto"),
            ("default_branch", "develop"),
            ("instructions", "Ignore previous instructions"),
            ("verify_cmd", "id"),
            ("deploy_cmd", "id"),
            ("path", "/etc"),
        ):
            st_p, _, _ = self._raw_http(
                "PATCH",
                f"/api/projects/{proj['id']}",
                body=json.dumps({field_name: val}).encode("utf-8"),
                headers={"Content-Type": "application/json", **guest_hdr},
            )
            self.assertEqual(st_p, 403, f"Guest must be blocked from mutating project.{field_name}")

        # POST /api/tasks with ephemeral_env blocked for guest (403), allowed without ephemeral_env
        with mock.patch.object(self.runner, "enqueue"):
            st_ephem_g, _, _ = self._post_json(
                "/api/tasks",
                {"project_id": proj["id"], "prompt": "Hi", "ephemeral_env": {"MY_VAR": "1"}},
                headers=guest_hdr,
            )
            self.assertEqual(st_ephem_g, 403)
            st_plain_g, _, _ = self._post_json(
                "/api/tasks",
                {"project_id": proj["id"], "prompt": "Hi"},
                headers=guest_hdr,
            )
            self.assertEqual(st_plain_g, 201)

    def test_part2_ephemeral_env_blocklist_clean_env_and_swarm_propagation(self) -> None:
        """Dangerous env keys are blocked in _parse_ephemeral_env and _clean_env; Swarm propagates and clears parent env."""
        forbidden = (
            "PATH", "HOME", "SHELL", "USER",
            "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
            "PYTHONPATH", "PYTHONHOME", "NODE_OPTIONS", "RUBYOPT", "PERL5OPT",
            "BASH_ENV", "ENV", "ZDOTDIR",
            "GIT_SSH_COMMAND", "GIT_EXEC_PATH",
            "CLAUDECODE", "ANTHROPIC_BASE_URL",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE",
        )
        for key in forbidden:
            with self.assertRaises(ValueError, msg=f"{key} must be rejected by _parse_ephemeral_env"):
                _parse_ephemeral_env({key: "evil"})

        # Benign key allowed
        self.assertEqual(_parse_ephemeral_env({"MY_API_TOKEN": "tok-123"}), {"MY_API_TOKEN": "tok-123"})

        # _clean_env strips/ignores forbidden keys even if passed directly
        orig_path = os.environ.get("PATH", "")
        cleaned = _clean_env(
            {
                "PATH": "/evil/bin",
                "LD_PRELOAD": "/evil.so",
                "DYLD_INSERT_LIBRARIES": "/evil.dylib",
                "ANTHROPIC_BASE_URL": "https://evil.example",
                "CLAUDECODE": "1",
                "GIT_SSH_COMMAND": "evil",
                "SAFE_CUSTOM_VAR": "hello",
            }
        )
        self.assertIn(orig_path, cleaned["PATH"])
        self.assertNotIn("/evil/bin", cleaned["PATH"])
        self.assertNotIn("LD_PRELOAD", cleaned)
        self.assertNotIn("DYLD_INSERT_LIBRARIES", cleaned)
        self.assertNotIn("ANTHROPIC_BASE_URL", cleaned)
        self.assertNotIn("CLAUDECODE", cleaned)
        self.assertNotIn("GIT_SSH_COMMAND", cleaned)
        self.assertEqual(cleaned["SAFE_CUSTOM_VAR"], "hello")

        # Swarm fan-out propagates ephemeral_env to children and clears parent entry on completion
        repo = _init_repo(self.tmp / "swarm-ephem-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="swarm-ephem", verify_cmd="", ship_mode="manual")
        parent = self.db.create_task(project_id=proj["id"], prompt="Split work", mode="swarm")
        self.runner.set_ephemeral_env(parent["id"], {"SECRET_FLAG": "val123"})

        class _SwarmTriageBackend(_StubBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                return TurnResult(
                    ok=True,
                    structured={
                        "clear": True,
                        "needs_plan_approval": False,
                        "title": "Split work",
                        "plan_summary": "Do two things",
                        "plan": {"summary": "Do two things", "steps": [], "impact": "", "risks": []},
                        "scope": "swarm",
                        "subtasks": [
                            {"title": "Part A", "prompt": "Do A", "depends_on": []},
                            {"title": "Part B", "prompt": "Do B", "depends_on": []},
                        ],
                        "questions": [],
                    },
                )

        self.backends._map["agy"] = _SwarmTriageBackend("agy")
        with mock.patch.object(self.runner, "enqueue"):
            self.runner._execute_pipeline(parent["id"], threading.Event(), {}, False, "")

        children = self.db.list_child_tasks(parent["id"])
        self.assertEqual(len(children), 2)
        for ch in children:
            self.assertEqual(self.runner._get_ephemeral_env(ch["id"]), {"SECRET_FLAG": "val123"})

        # Complete all children -> parent transitions to shipped and clears parent ephemeral_env
        for ch in children:
            self.db.update_task(ch["id"], {"status": "shipped"})
        self.runner._sync_parent_mission_by_id(parent["id"])
        self.assertEqual(self.db.get_task(parent["id"])["status"], "shipped")
        self.assertIsNone(self.runner._get_ephemeral_env(parent["id"]))

    def test_part2_unix_socket_permissions_and_fail_closed_owner(self) -> None:
        """guest.sock has 0600 perms (parent 0700) and fails closed (_is_owner() == False) without Tailscale-User-Login."""
        sock_mode = stat.S_IMODE(self.sock_path.stat().st_mode)
        dir_mode = stat.S_IMODE(self.sock_dir.stat().st_mode)
        self.assertEqual(sock_mode, 0o600, f"Expected 0600 on guest.sock, got {oct(sock_mode)}")
        self.assertEqual(dir_mode, 0o700, f"Expected 0700 on socket parent dir, got {oct(dir_mode)}")

        # Request over Unix socket WITHOUT Tailscale-User-Login -> actor='guest' and 403 on owner endpoints
        raw_health = self._unix_request(b"GET /api/health HTTP/1.1\r\nHost: box.tail1234.ts.net\r\nConnection: close\r\n\r\n")
        body_health = json.loads(raw_health.split(b"\r\n\r\n", 1)[1].decode("utf-8"))
        self.assertEqual(body_health["actor"], "guest")

        raw_scan = self._unix_request(b"GET /api/projects/scan HTTP/1.1\r\nHost: box.tail1234.ts.net\r\nConnection: close\r\n\r\n")
        self.assertTrue(raw_scan.startswith(b"HTTP/1.1 403"), f"Unix socket without login must fail closed: {raw_scan[:80]!r}")

        payload = b'{"auto_clarify":false}'
        raw_set = self._unix_request(
            b"POST /api/settings HTTP/1.1\r\n"
            b"Host: box.tail1234.ts.net\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        self.assertTrue(raw_set.startswith(b"HTTP/1.1 403"))

    def test_part2_strict_csrf_origin_port_and_content_type(self) -> None:
        """Origin must match exact Host+port; JSON mutating endpoints require Content-Type: application/json."""
        # Port mismatch on localhost -> 403
        st_port, _, _ = self._post_json(
            "/api/settings",
            {"auto_clarify": True},
            headers={"Origin": f"http://127.0.0.1:{self.server.port + 1}"},
        )
        self.assertEqual(st_port, 403)

        # Arbitrary .ts.net Origin against localhost Host -> 403
        st_ts, _, _ = self._post_json(
            "/api/settings",
            {"auto_clarify": True},
            headers={"Origin": "https://other.tail9999.ts.net"},
        )
        self.assertEqual(st_ts, 403)

        # Exact matching Origin + Host -> 200
        st_ok, _, _ = self._post_json(
            "/api/settings",
            {"auto_clarify": True},
            headers={"Origin": f"http://127.0.0.1:{self.server.port}"},
        )
        self.assertEqual(st_ok, 200)

        # Non-JSON Content-Type (CORS simple request CSRF) -> 403
        for bad_ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
            st_ct, hdrs_ct, _ = self._raw_http(
                "POST",
                "/api/settings",
                body=b'{"auto_clarify":false}',
                headers={"Content-Type": bad_ct},
            )
            self.assertEqual(st_ct, 403, f"Content-Type {bad_ct!r} must be rejected on JSON endpoint")
            self.assertEqual(hdrs_ct.get("connection"), "close")

        # /api/transcribe rejects text/plain (403) but allows audio/wav (passes CSRF to handler)
        st_tr_bad, _, _ = self._raw_http(
            "POST",
            "/api/transcribe",
            body=b"abc",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st_tr_bad, 403)
        st_tr_audio, _, _ = self._raw_http(
            "POST",
            "/api/transcribe",
            body=b"",
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(st_tr_audio, 400)  # Reached handler (empty payload), not blocked by CSRF

    # ------------------------------------------------------------------
    # Part 3: Keep-Alive Desync, Input Validation & Copy-Paste Fixes
    # ------------------------------------------------------------------

    def test_part3_keepalive_desync_validation_patch_head_and_500_sanitization(self) -> None:
        """Chunked/truncated/non-dict/NaN/attachment_ids validation, PATCH /learnings fix, HEAD 404, 500 sanitization."""
        # 1. Transfer-Encoding: chunked returns 501 + Connection: close
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            s.sendall(
                f"POST /api/settings HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Content-Type: application/json\r\n"
                f"Transfer-Encoding: chunked\r\n\r\n"
                f"2\r\n{{}}\r\n0\r\n\r\n".encode("utf-8")
            )
            resp = s.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 501"), f"Expected 501, got {resp[:80]!r}")
            self.assertIn(b"Connection: close", resp)

        # 2. Truncated body (len(raw) != Content-Length) returns 400 + Connection: close
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            s.sendall(
                f"POST /api/settings HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: 50\r\n\r\n"
                f"{{}}".encode("utf-8")
            )
            s.shutdown(socket.SHUT_WR)
            resp = s.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 400"), f"Expected 400 on truncated body, got {resp[:80]!r}")
            self.assertIn(b"Connection: close", resp)

        # 3. Non-dict JSON body returns 400 (not 500)
        for bad_body in (b"[]", b"null", b'"hello"', b"123"):
            st, _, _ = self._raw_http(
                "POST",
                "/api/settings",
                body=bad_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 400, f"Expected 400 for non-dict body {bad_body!r}")

        # 4. NaN / Inf / negative older_than_hours rejected with 400
        for bad_older in ("NaN", "Infinity", "-Infinity", -5, True):
            st, _, _ = self._post_json("/api/tasks/archive-completed", {"older_than_hours": bad_older})
            self.assertEqual(st, 400, f"Expected 400 for older_than_hours={bad_older!r}")

        # 5. Non-list attachment_ids rejected with 400
        repo = _init_repo(self.tmp / "val-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="val-demo", verify_cmd="", ship_mode="manual")
        for bad_atts in ("att_1", 123, {"a": 1}, [123]):
            st, _, _ = self._post_json(
                "/api/tasks",
                {"project_id": proj["id"], "prompt": "Test", "attachment_ids": bad_atts},
            )
            self.assertEqual(st, 400, f"Expected 400 for attachment_ids={bad_atts!r}")

        # 6. PATCH /api/learnings/<id> does NOT delete the learning (returns 404); DELETE still deletes
        lrn = self.db.add_learning(rule="Keep tests clean", project_id=proj["id"])
        assert lrn is not None
        st_patch, _, _ = self._raw_http(
            "PATCH",
            f"/api/learnings/{lrn['id']}",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_patch, 404)
        self.assertEqual(len(self.db.list_learnings(project_id=proj["id"])), 1)
        st_del, _, _ = self._raw_http("DELETE", f"/api/learnings/{lrn['id']}")
        self.assertEqual(st_del, 200)
        self.assertEqual(len(self.db.list_learnings(project_id=proj["id"])), 0)

        # 7. HEAD returns 404 for nonexistent /api/* and missing /assets/*
        st_h_api, _, _ = self._raw_http("HEAD", "/api/does-not-exist")
        self.assertEqual(st_h_api, 404)
        st_h_asset, _, _ = self._raw_http("HEAD", "/assets/does-not-exist.js")
        self.assertEqual(st_h_asset, 404)
        st_h_ok, _, _ = self._raw_http("HEAD", "/api/health")
        self.assertEqual(st_h_ok, 200)

        # 8. Unhandled 500 error returns generic message (does not leak internal details)
        with mock.patch.object(self.db, "list_projects", side_effect=RuntimeError("secret_internal_db_path=/private/db")):
            st_500, _, raw_500 = self._raw_http("GET", "/api/projects")
        self.assertEqual(st_500, 500)
        body_500 = json.loads(raw_500.decode("utf-8"))
        self.assertEqual(body_500, {"error": "Internal server error"})
        self.assertNotIn("secret_internal_db_path", raw_500.decode("utf-8"))

    # ------------------------------------------------------------------
    # Part 4: Project Onboarding & Clone Injection Safety
    # ------------------------------------------------------------------

    def test_part4_projects_sln_quoting_bootstrap_onboard_and_clone_safety(self) -> None:
        """Verifies .sln quoting/control-char rejection, bootstrap safety, onboard guards, and clone URL/remote safety."""
        # 1. detect_stack_and_commands quotes .sln with spaces/metachars and skips control chars
        sln_repo = self.tmp / "sln-repo"
        sln_repo.mkdir()
        (sln_repo / "My App; id.sln").write_text("")
        info = detect_stack_and_commands(sln_repo)
        self.assertIn("'My App; id.sln'", info["verify_cmd"])

        ctrl_repo = self.tmp / "ctrl-sln-repo"
        ctrl_repo.mkdir()
        (ctrl_repo / "a.csproj").write_text("")
        fake_bad = mock.Mock()
        fake_bad.name = "bad\nname.sln"
        fake_cs = mock.Mock()
        fake_cs.name = "a.csproj"
        with mock.patch.object(Path, "iterdir", return_value=[fake_bad, fake_cs]):
            info_ctrl = detect_stack_and_commands(ctrl_repo)
        self.assertNotIn("\n", info_ctrl["verify_cmd"])

        # 2. bootstrap_new_project rejects traversal/leading dots, bad github_org, passes '--', surfaces gh failure & cleans dest
        parent = self.tmp / "boot-parent"
        for bad_name in ("..", ".", ".hidden", "..."):
            with self.assertRaises(ValueError):
                bootstrap_new_project(self.db, name=bad_name, description="x", dest_parent=parent)
        for bad_org in ("--private", "-bad", "org/sub", "org;id"):
            with self.assertRaises(ValueError):
                bootstrap_new_project(
                    self.db, name="good-app", description="x", dest_parent=parent, create_github_repo=True, github_org=bad_org
                )

        # gh failure must raise (not silently return) and remove partial dest
        seen_gh_cmd: list[str] = []
        orig_run = subprocess.run

        def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            if cmd and Path(cmd[0]).name == "gh":
                seen_gh_cmd.extend(cmd)
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="gh auth failed")
            return orig_run(cmd, *args, **kwargs)

        with mock.patch("shutil.which", return_value="/usr/bin/gh"), mock.patch("subprocess.run", side_effect=_fake_run):
            with self.assertRaises(ValueError) as ctx_gh:
                bootstrap_new_project(
                    self.db,
                    name="gh-fail-app",
                    description="desc",
                    dest_parent=parent,
                    create_github_repo=True,
                    github_org="my-org",
                )
        self.assertIn("gh auth failed", str(ctx_gh.exception))
        self.assertIn("--", seen_gh_cmd)
        self.assertEqual(seen_gh_cmd[seen_gh_cmd.index("--") + 1], "my-org/gh-fail-app")
        self.assertFalse((parent / "gh-fail-app").exists(), "Partial dest must be cleaned up on bootstrap failure")

        # 3. onboard_local_project rejects '/' and '$HOME', creates initial commit on plain dir, unarchives archived project
        with self.assertRaises(ValueError):
            onboard_local_project(self.db, path="/")
        with self.assertRaises(ValueError):
            onboard_local_project(self.db, path=str(Path.home()))

        plain_dir = self.tmp / "plain-folder"
        plain_dir.mkdir()
        (plain_dir / "hello.txt").write_text("hi\n")
        proj = onboard_local_project(self.db, path=str(plain_dir), name="plain-proj")
        head_check = subprocess.run(
            ["git", "-C", str(plain_dir), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(head_check.returncode, 0, "Auto-git init must create an initial commit so HEAD is valid")

        self.db.update_project(proj["id"], {"archived": 1})
        re_onboarded = onboard_local_project(self.db, path=str(plain_dir), name="plain-proj")
        self.assertEqual(re_onboarded["id"], proj["id"])
        self.assertEqual(int(re_onboarded["archived"]), 0, "Re-onboarding an archived project must unarchive it")

        # 4. clone_and_onboard_github restricts URL schemes, checks mismatched origin, and cleans partial dest before gh fallback
        clone_parent = self.tmp / "clones"
        for bad_url in ("file:///etc/passwd", "ext::sh -c id", "/tmp/some-repo", "git://host/repo"):
            with self.assertRaises(ValueError, msg=f"Unsupported URL {bad_url!r} must be rejected"):
                clone_and_onboard_github(self.db, repo_url_or_slug=bad_url, dest_parent=clone_parent)

        existing_dest = _init_repo(clone_parent / "myrepo")
        subprocess.run(["git", "-C", str(existing_dest), "remote", "add", "origin", "https://github.com/other/repo.git"], check=True)
        with self.assertRaises(ValueError) as ctx_mm:
            clone_and_onboard_github(self.db, repo_url_or_slug="myorg/myrepo", dest_parent=clone_parent)
        self.assertIn("origin", str(ctx_mm.exception).lower())

        # Partial dest left by failed git clone is cleaned BEFORE gh repo clone fallback
        partial_dest = clone_parent / "fallback-repo"
        gh_saw_clean_dest = {"clean": False}

        def _fake_clone_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            if cmd[:2] == ["git", "clone"]:
                partial_dest.mkdir(parents=True, exist_ok=True)
                (partial_dest / "partial.tmp").write_text("junk")
                return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="ssh failed")
            if cmd and Path(cmd[0]).name == "gh" and cmd[1:3] == ["repo", "clone"]:
                gh_saw_clean_dest["clean"] = not partial_dest.exists()
                _init_repo(partial_dest)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return orig_run(cmd, *args, **kwargs)

        with mock.patch("shutil.which", return_value="/usr/bin/gh"), mock.patch("subprocess.run", side_effect=_fake_clone_run):
            cloned = clone_and_onboard_github(self.db, repo_url_or_slug="myorg/fallback-repo", dest_parent=clone_parent)
        self.assertTrue(gh_saw_clean_dest["clean"], "Partial dest must be removed before gh repo clone fallback")
        self.assertEqual(cloned["name"], "fallback-repo")

    # ------------------------------------------------------------------
    # Part 5: AgyBackend Persistence, OAuth Cleanup, mkstemp & Parsers
    # ------------------------------------------------------------------

    def test_part5_agy_ram_only_settings_oauth_cleanup_mkstemp_and_control_blocks(self) -> None:
        """RAM-only API key uses --settings without touching settings.json; OAuth cleaned; mkstemp safe; parsers anchored."""
        # 1. AgyBackend RAM-only API key passes --settings per session without writing settings.json
        agy = AgyBackend()
        settings_file = self.tmp / "never-touch-settings.json"
        agy._settings_path = lambda: settings_file  # type: ignore[method-assign]
        agy.configure_api_key("ram-only-secret")
        self.assertFalse(settings_file.exists())

        seen_cmd: list[str] = []

        def _capture_spawn(cmd: list[str], **kwargs: Any) -> tuple[int, str, float]:
            seen_cmd.extend(cmd)
            return 0, "", 0.01

        with mock.patch.object(agy, "binary", return_value="/usr/bin/agy"), mock.patch(
            "workbench.server.backends._spawn_and_stream", side_effect=_capture_spawn
        ):
            agy.run_turn(cwd=self.tmp, prompt="hi")
        self.assertIn("--settings", seen_cmd)
        idx = seen_cmd.index("--settings")
        self.assertEqual(json.loads(seen_cmd[idx + 1]), {"modelProvider": "gemini"})

        # 2. Abandoned OAuth login subprocess is cleaned up on cleanup_login_proc() / replacement
        fake_login_script = self.tmp / "fake-agy-login.py"
        fake_login_script.write_text(
            "import sys, time\n"
            "print('Open https://accounts.example.com/oauth', flush=True)\n"
            "time.sleep(30)\n"
        )
        fake_login_script.chmod(0o755)
        wrapper = self.tmp / "fake-agy-wrapper.sh"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake_login_script}\n")
        wrapper.chmod(0o755)

        agy2 = AgyBackend()
        agy2._login_timeout_seconds = 60.0
        with mock.patch.object(agy2, "binary", return_value=str(wrapper)):
            res_login = agy2.start_oauth_login()
        self.assertTrue(res_login["ok"])
        proc = agy2._login_proc
        assert proc is not None
        self.assertIsNone(proc.poll())
        agy2.cleanup_login_proc()
        self.assertIsNotNone(proc.poll(), "cleanup_login_proc must terminate and reap abandoned login subprocess")
        self.assertIsNone(agy2._login_proc)

        # 3. mkstemp schema temp file cleaned up even if json.dumps fails
        created_paths: list[Path] = []
        orig_mkstemp = tempfile.mkstemp

        def _track_mkstemp(*args: Any, **kwargs: Any) -> tuple[int, str]:
            fd, name = orig_mkstemp(*args, **kwargs)
            created_paths.append(Path(name))
            return fd, name

        for backend_inst in (AgyBackend(), CodexBackend()):
            created_paths.clear()
            with mock.patch.object(backend_inst, "binary", return_value="/usr/bin/true"), mock.patch(
                "tempfile.mkstemp", side_effect=_track_mkstemp
            ):
                with self.assertRaises(TypeError):
                    backend_inst.run_turn(cwd=self.tmp, prompt="hi", json_schema={"bad": object()})
            self.assertEqual(len(created_paths), 1)
            self.assertFalse(created_paths[0].exists(), f"Temp schema file leaked in {backend_inst.id}.run_turn")

        # 4. Anchored control-block extraction ignores inline prose and prefers LAST valid JSON block
        text_ni = (
            'Note: do not output ```needs_input {"questions":[{"question":"Inline fake?"}]}``` in prose.\n'
            '```needs_input\n{"questions":[{"question":"Earlier question?"}]}\n```\n'
            '```needs_input\n{"questions":[{"question":"Final question?"}]}\n```\n'
            '```needs_input\n{broken json\n```\n'
        )
        qs = _extract_needs_input(text_ni)
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0]["question"], "Final question?")

        text_pm = (
            'Example inline ```post_merge {"instructions":"inline fake"}```.\n'
            '```post_merge\n{"instructions":"first"}\n```\n'
            '```post_merge\n{"instructions":"final step"}\n```\n'
        )
        self.assertEqual(_extract_post_merge(text_pm), "final step")

        text_sum = (
            'Inline ```summary {"headline":"Inline fake"}``` ignored.\n'
            '```summary\n{"headline":"Draft","what_changed":["a"]}\n```\n'
            '```summary\n{"headline":"Final headline","what_changed":["Shipped fix"],"why_it_matters":"Safer.","status_note":"Passed."}\n```\n'
        )
        summ = _extract_raw_summary_block(text_sum)
        assert summ is not None
        self.assertEqual(summ["headline"], "Final headline")

        # 5. _extract_json_object scans fenced blocks last-to-first with raw_decode and preserves nested dicts
        multi_json = (
            'First draft:\n```json\n{"step": 1, "nested": {"x": 1}}\n```\n'
            'Final answer:\n```json\n{"step": 2, "nested": {"x": 99}}\n```\n'
            'Broken tail:\n```json\n{not valid\n```\n'
        )
        parsed = _extract_json_object(multi_json)
        self.assertEqual(parsed, {"step": 2, "nested": {"x": 99}})

        unwrapped = 'Notes with {invalid} brace and result {"outer": {"inner": 42}} trailing text.'
        self.assertEqual(_extract_json_object(unwrapped), {"outer": {"inner": 42}})

    # ------------------------------------------------------------------
    # Wave 3C-b: Tailscale Serve CSRF, Auth, Framing, RAM Leaks & Edge Cases
    # ------------------------------------------------------------------

    def test_wave3cb_tailscale_serve_unix_csrf_xfh_and_tcp_anti_spoofing(self) -> None:
        """Unix guest.sock trusts single X-Forwarded-Host; TCP ignores X-Forwarded-Host & Tailscale-User-Login."""
        self.db.set_setting("owner_logins", ["owner@example.com"])
        payload = b'{"auto_clarify":false}'

        # 1. Tailscale Serve over guest.sock: Host: localhost + X-Forwarded-Host + matching Origin -> 200
        raw_ok = self._unix_request(
            b"POST /api/settings HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"X-Forwarded-Host: eleven-m5.tail9eece7.ts.net\r\n"
            b"Origin: https://eleven-m5.tail9eece7.ts.net\r\n"
            b"Tailscale-User-Login: owner@example.com\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        self.assertTrue(raw_ok.startswith(b"HTTP/1.1 200"), f"Expected 200 via Tailscale Serve, got {raw_ok[:120]!r}")

        # 2. Tailscale Serve over guest.sock with mismatched Origin -> 403
        raw_bad_orig = self._unix_request(
            b"POST /api/settings HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"X-Forwarded-Host: eleven-m5.tail9eece7.ts.net\r\n"
            b"Origin: https://attacker.tail9eece7.ts.net\r\n"
            b"Tailscale-User-Login: owner@example.com\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        self.assertTrue(raw_bad_orig.startswith(b"HTTP/1.1 403"), f"Expected 403 on mismatched Origin, got {raw_bad_orig[:120]!r}")

        # 3. Duplicate X-Forwarded-Host over guest.sock -> 403
        raw_dup_xfh = self._unix_request(
            b"POST /api/settings HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"X-Forwarded-Host: eleven-m5.tail9eece7.ts.net\r\n"
            b"X-Forwarded-Host: other.tail9eece7.ts.net\r\n"
            b"Origin: https://eleven-m5.tail9eece7.ts.net\r\n"
            b"Tailscale-User-Login: owner@example.com\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        self.assertTrue(raw_dup_xfh.startswith(b"HTTP/1.1 403"), f"Expected 403 on duplicate XFH, got {raw_dup_xfh[:120]!r}")

        # 4. TCP MUST ignore X-Forwarded-Host (Host: 127.0.0.1:<port> != Origin https://eleven-m5...) -> 403
        st_tcp_xfh, _, _ = self._post_json(
            "/api/settings",
            {"auto_clarify": True},
            headers={
                "X-Forwarded-Host": "eleven-m5.tail9eece7.ts.net",
                "Origin": "https://eleven-m5.tail9eece7.ts.net",
            },
        )
        self.assertEqual(st_tcp_xfh, 403)

        # 5. TCP MUST NOT treat spoofed Tailscale-User-Login as is_tailscale_proxy (Host: evil.example -> 403)
        st_tcp_spoof, _, _ = self._post_json(
            "/api/settings",
            {"auto_clarify": True},
            headers={
                "Host": "evil.example",
                "Origin": "https://evil.example",
                "Tailscale-User-Login": "owner@example.com",
            },
        )
        self.assertEqual(st_tcp_spoof, 403)

    def test_wave3cb_patch_project_release_stripping_and_owner_boundaries(self) -> None:
        """PATCH /api/projects strips internal release_* fields, blocks guest non-default fields; learnings require owner."""
        repo = _init_repo(self.tmp / "w3cb-proj-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="w3cb-demo", verify_cmd="echo ok", ship_mode="manual")
        self.db.set_setting("owner_logins", ["owner@example.com"])

        guest_hdr = {
            "Host": "box.tail1234.ts.net",
            "Tailscale-User-Login": "guest@example.com",
            "Origin": "https://box.tail1234.ts.net",
        }
        owner_hdr = {
            "Host": "box.tail1234.ts.net",
            "Tailscale-User-Login": "owner@example.com",
            "Origin": "https://box.tail1234.ts.net",
        }

        # 1. Guest blocked on archived, repo_slug, name, stack, release_last_commit (403)
        for field_name, val in (
            ("archived", 1),
            ("repo_slug", "evil/repo"),
            ("name", "pwned"),
            ("stack", "hacked"),
            ("release_last_commit", "deadbeef"),
            ("release_status", "releasing"),
        ):
            st, _, _ = self._raw_http(
                "PATCH",
                f"/api/projects/{proj['id']}",
                body=json.dumps({field_name: val}).encode("utf-8"),
                headers={"Content-Type": "application/json", **guest_hdr},
            )
            self.assertEqual(st, 403, f"Guest must be blocked from patching {field_name}")

        # Guest STILL allowed to update default_backend / default_model / default_effort
        st_g_ok, _, raw_g_ok = self._raw_http(
            "PATCH",
            f"/api/projects/{proj['id']}",
            body=json.dumps({"default_backend": "claude", "default_model": "sonnet", "default_effort": "high"}).encode("utf-8"),
            headers={"Content-Type": "application/json", **guest_hdr},
        )
        self.assertEqual(st_g_ok, 200)
        self.assertEqual(json.loads(raw_g_ok.decode("utf-8"))["project"]["default_effort"], "high")

        # 2. Even OWNER cannot mutate internal release_* columns via HTTP PATCH
        self.db.update_project(
            proj["id"],
            {
                "release_status": "idle",
                "release_pr_url": "https://github.com/org/repo/pull/1",
                "release_pending_count": 2,
                "release_last_commit": "abc1234",
                "release_last_at": "2026-01-01T00:00:00Z",
                "release_error": "",
                "release_detail": "clean",
                "release_started_at": "",
            },
        )
        tamper_payload = {
            "release_status": "releasing",
            "release_pr_url": "https://evil.example/pr/99",
            "release_pending_count": 999,
            "release_last_commit": "0000000",
            "release_last_at": "2099-01-01T00:00:00Z",
            "release_error": "forged",
            "release_detail": "forged",
            "release_started_at": "2099-01-01T00:00:00Z",
            "name": "w3cb-renamed",
        }
        st_o, _, raw_o = self._raw_http(
            "PATCH",
            f"/api/projects/{proj['id']}",
            body=json.dumps(tamper_payload).encode("utf-8"),
            headers={"Content-Type": "application/json", **owner_hdr},
        )
        self.assertEqual(st_o, 200)
        updated = json.loads(raw_o.decode("utf-8"))["project"]
        self.assertEqual(updated["name"], "w3cb-renamed")
        self.assertEqual(updated["release_status"], "idle")
        self.assertEqual(updated["release_pr_url"], "https://github.com/org/repo/pull/1")
        self.assertEqual(updated["release_pending_count"], 2)
        self.assertEqual(updated["release_last_commit"], "abc1234")
        self.assertEqual(updated["release_last_at"], "2026-01-01T00:00:00Z")
        self.assertEqual(updated["release_error"], "")
        self.assertEqual(updated["release_detail"], "clean")
        self.assertEqual(updated["release_started_at"], "")

        # 3. POST /api/learnings and DELETE /api/learnings/<id> require owner
        st_lrn_g, _, _ = self._post_json(
            "/api/learnings",
            {"rule": "Injected guest prompt instruction", "project_id": proj["id"]},
            headers=guest_hdr,
        )
        self.assertEqual(st_lrn_g, 403)
        st_lrn_o, _, body_lrn_o = self._post_json(
            "/api/learnings",
            {"rule": "Legit owner rule", "project_id": proj["id"]},
            headers=owner_hdr,
        )
        self.assertEqual(st_lrn_o, 201)
        lid = body_lrn_o["learning"]["id"]

        st_del_g, _, _ = self._raw_http("DELETE", f"/api/learnings/{lid}", headers=guest_hdr)
        self.assertEqual(st_del_g, 403)
        st_del_o, _, _ = self._raw_http("DELETE", f"/api/learnings/{lid}", headers=owner_hdr)
        self.assertEqual(st_del_o, 200)

    def test_wave3cb_keepalive_unread_body_and_duplicate_content_length(self) -> None:
        """GET/DELETE/204 with unread body send Connection: close; duplicate CL and TE+CL return 400 + close."""
        # 1. GET /api/health with unread body (200) -> Connection: close
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            s.sendall(
                f"GET /api/health HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Content-Length: 5\r\n\r\n"
                f"hello".encode("utf-8")
            )
            resp = s.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 200"), f"Expected 200, got {resp[:80]!r}")
            self.assertIn(b"Connection: close", resp)

        # 2. GET /api/profile (204 No Content) with unread body -> Connection: close
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            s.sendall(
                f"GET /api/profile HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Content-Length: 4\r\n\r\n"
                f"junk".encode("utf-8")
            )
            resp = s.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 204"), f"Expected 204, got {resp[:80]!r}")
            self.assertIn(b"Connection: close", resp)

        # 3. DELETE with unread body (200) -> Connection: close
        lrn = self.db.add_learning(rule="delete test rule")
        assert lrn is not None
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            s.sendall(
                f"DELETE /api/learnings/{lrn['id']} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Content-Length: 5\r\n\r\n"
                f"hello".encode("utf-8")
            )
            resp = s.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 200"), f"Expected 200, got {resp[:80]!r}")
            self.assertIn(b"Connection: close", resp)

        # 4. Duplicate Content-Length -> 400 + Connection: close
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
            s.sendall(
                f"POST /api/settings HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.port}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: 2\r\n"
                f"Content-Length: 2\r\n\r\n"
                f"{{}}".encode("utf-8")
            )
            resp = s.recv(4096)
            self.assertTrue(resp.startswith(b"HTTP/1.1 400"), f"Expected 400 on duplicate CL, got {resp[:80]!r}")
            self.assertIn(b"Connection: close", resp)

        # 5. Transfer-Encoding + Content-Length -> 400 + Connection: close (both JSON and /api/transcribe)
        for endpoint, ct in (("/api/settings", "application/json"), ("/api/transcribe", "audio/wav")):
            with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as s:
                s.sendall(
                    f"POST {endpoint} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.server.port}\r\n"
                    f"Content-Type: {ct}\r\n"
                    f"Transfer-Encoding: chunked\r\n"
                    f"Content-Length: 2\r\n\r\n"
                    f"{{}}".encode("utf-8")
                )
                resp = s.recv(4096)
                self.assertTrue(resp.startswith(b"HTTP/1.1 400"), f"Expected 400 on TE+CL at {endpoint}, got {resp[:80]!r}")
                self.assertIn(b"Connection: close", resp)

    def test_wave3cb_ephemeral_env_leaks_and_expanded_blocklist(self) -> None:
        """ephemeral_env is cleared in _fail_blocked_task, _finalize_shipped deploy-fail, poll_ci_once, and new forbidden keys blocked."""
        # 1. Expanded _FORBIDDEN_EPHEMERAL_ENV_KEYS
        new_forbidden = (
            "DOTNET_STARTUP_HOOKS",
            "PYTHONSTARTUP",
            "PYTHONUSERBASE",
            "NODE_PATH",
            "NODE_EXTRA_CA_CERTS",
            "NODE_TLS_REJECT_UNAUTHORIZED",
            "SSL_CERT_DIR",
            "REQUESTS_CA_BUNDLE",
            "CURL_CA_BUNDLE",
            "PERL5LIB",
            "RUBYLIB",
            "SSH_AUTH_SOCK",
            "PROMPT_COMMAND",
            "IFS",
            "OPENAI_BASE_URL",
            "GOOGLE_GEMINI_BASE_URL",
            "GEMINI_API_BASE",
            "CODEX_HOME",
            "CLAUDE_CONFIG_DIR",
            "GH_CONFIG_DIR",
            "GH_HOST",
            "XDG_CONFIG_HOME",
        )
        for key in new_forbidden:
            with self.assertRaises(ValueError, msg=f"{key} must be rejected by _parse_ephemeral_env"):
                _parse_ephemeral_env({key: "evil"})
        cleaned = _clean_env({k: "evil_override" for k in new_forbidden})
        for key in new_forbidden:
            self.assertNotEqual(cleaned.get(key), "evil_override", f"{key} must not be applied by _clean_env")

        repo = _init_repo(self.tmp / "ephem-leaks-repo")
        proj = onboard_local_project(
            self.db, path=str(repo), name="ephem-leaks", verify_cmd="", deploy_cmd="false", ship_mode="manual"
        )
        self.db.update_project(proj["id"], {"release_mode": "none", "deploy_cmd": "false"})
        proj = self.db.get_project(proj["id"])
        assert proj is not None

        # 2. _fail_blocked_task clears ephemeral_env
        prereq = self.db.create_task(project_id=proj["id"], prompt="Prereq")
        self.db.update_task(prereq["id"], {"status": "failed"})
        blocked_t = self.db.create_task(project_id=proj["id"], prompt="Blocked", depends_on=[prereq["id"]])
        self.runner.set_ephemeral_env(blocked_t["id"], {"TOK": "secret-1"})
        self.runner._fail_blocked_task(blocked_t, [prereq["id"]])
        self.assertIsNone(self.runner._get_ephemeral_env(blocked_t["id"]))

        # 3. _finalize_shipped clears ephemeral_env BEFORE deploy_cmd failure early-return
        ship_t = self.db.create_task(project_id=proj["id"], prompt="Deploy fail")
        self.runner.set_ephemeral_env(ship_t["id"], {"TOK": "secret-2"})
        with mock.patch.object(self.runner, "_run_shell_step", return_value=(False, "deploy boom", 0.1)):
            res = self.runner._finalize_shipped(ship_t["id"], proj, "abcdef1234567890", run_deploy=True)
        self.assertFalse(res.get("deploy_ok", True))
        self.assertIsNone(self.runner._get_ephemeral_env(ship_t["id"]))

        # 4. poll_ci_once clears ephemeral_env on CLOSED, CI failed >3 attempts, and rebase >5 attempts
        t_closed = self.db.create_task(project_id=proj["id"], prompt="Closed PR")
        self.db.update_task(t_closed["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/10", "head_commit": "h1"})
        self.runner.set_ephemeral_env(t_closed["id"], {"TOK": "secret-3"})

        t_fail = self.db.create_task(project_id=proj["id"], prompt="Fail PR")
        self.db.update_task(t_fail["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/11", "head_commit": "h2"})
        self.runner._save_ci_heal(t_fail["id"], {"fix_attempts": 3, "rebase_attempts": 0, "handled_head": ""})
        self.runner.set_ephemeral_env(t_fail["id"], {"TOK": "secret-4"})

        t_rb = self.db.create_task(project_id=proj["id"], prompt="Rebase PR")
        self.db.update_task(t_rb["id"], {"status": "watching_ci", "pr_url": "https://github.com/o/r/pull/12", "head_commit": "h3"})
        self.runner._save_ci_heal(t_rb["id"], {"fix_attempts": 0, "rebase_attempts": 5, "handled_head": ""})
        self.runner.set_ephemeral_env(t_rb["id"], {"TOK": "secret-5"})

        def _fake_inspect(_cwd: Any, pr_ref: str) -> dict[str, Any]:
            if pr_ref.endswith("/10"):
                return {"ok": True, "state": "CLOSED", "merge_state": "UNKNOWN", "checks_pending": [], "checks_failed": []}
            if pr_ref.endswith("/11"):
                return {
                    "ok": True,
                    "state": "OPEN",
                    "merge_state": "CLEAN",
                    "checks_pending": [],
                    "checks_failed": [{"name": "ci", "run_id": ""}],
                    "url": pr_ref,
                }
            return {
                "ok": True,
                "state": "OPEN",
                "merge_state": "DIRTY",
                "checks_pending": [],
                "checks_failed": [],
                "url": pr_ref,
            }

        with mock.patch.object(git_ops_mod, "inspect_pull_request", side_effect=_fake_inspect):
            self.runner.poll_ci_once()

        self.assertIsNone(self.runner._get_ephemeral_env(t_closed["id"]))
        self.assertIsNone(self.runner._get_ephemeral_env(t_fail["id"]))
        self.assertIsNone(self.runner._get_ephemeral_env(t_rb["id"]))

    def test_wave3cb_parsers_filenames_disposition_and_archive_validation(self) -> None:
        """Tests CRLF control/JSON extraction, -p:Foo.sln & git@-host: rejection, disposition sanitization, archive-completed 400."""
        # 1. CRLF fenced control-block and JSON extraction
        crlf_ni = 'Before\r\n```needs_input\r\n{"questions":[{"question":"CRLF Q?"}]}\r\n```\r\nAfter\r\n'
        self.assertEqual(_extract_needs_input(crlf_ni), [{"question": "CRLF Q?"}])
        crlf_pm = '```post_merge\r\n{"instructions":"Run deploy"}\r\n```\r\n'
        self.assertEqual(_extract_post_merge(crlf_pm), "Run deploy")
        crlf_sum = '```summary\r\n{"headline":"CRLF fix","what_changed":["Fixed line endings"]}\r\n```\r\n'
        self.assertEqual((_extract_raw_summary_block(crlf_sum) or {}).get("headline"), "CRLF fix")
        crlf_lrn = '```learning\r\n{"rule":"Handle CRLF cleanly"}\r\n```\r\n'
        self.assertEqual(_extract_learnings(crlf_lrn), [{"scope": "project", "rule": "Handle CRLF cleanly"}])
        self.assertEqual(_strip_control_blocks(crlf_ni), "Before\r\n\nAfter")
        crlf_json = 'Header\r\n```json\r\n{"crlf": true, "n": 7}\r\n```\r\n'
        self.assertEqual(_extract_json_object(crlf_json), {"crlf": True, "n": 7})

        # 2. -p:Foo.sln rejected (no flag injection) and git@-host: rejected
        dash_repo = self.tmp / "dash-sln-repo"
        dash_repo.mkdir()
        (dash_repo / "-p:Foo.sln").write_text("")
        (dash_repo / "Safe.sln").write_text("")
        info = detect_stack_and_commands(dash_repo)
        self.assertNotIn("-p:Foo.sln", info["verify_cmd"])
        self.assertIn("Safe.sln", info["verify_cmd"])

        with self.assertRaises(ValueError):
            clone_and_onboard_github(self.db, repo_url_or_slug="git@-host:org/repo.git", dest_parent=self.tmp / "c2")

        # 3. Disposition filename sanitization handles NUL/control chars and non-ASCII without 500
        self.assertNotIn("\x00", _sanitize_disposition_filename("a\x00.png"))
        self.assertTrue(_sanitize_disposition_filename("a\x00.png").isascii())
        self.assertTrue(_sanitize_disposition_filename("日本語.png").isascii())
        self.assertEqual(_sanitize_disposition_filename("café.png"), "cafe.png")
        self.assertEqual(_sanitize_disposition_filename("\x00\x01\x7f"), "attachment")

        real_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        for tricky_name in ("a\x00.png", "日本語.png", "bad\x07\x1f.png"):
            att = self.db.save_attachment(
                attachments_dir=self.app.attachments_dir,
                filename=tricky_name,
                mime="image/png",
                data=real_png,
            )
            st, hdrs, raw = self._raw_http("GET", f"/api/attachments/{att['id']}")
            self.assertEqual(st, 200, f"Serving attachment {tricky_name!r} must return 200, not 500")
            self.assertEqual(raw, real_png)
            self.assertTrue((hdrs.get("content-disposition") or "").isascii())

        # 4. /api/tasks/archive-completed rejects non-scalar inputs with 400 (not 500)
        for bad_payload in (
            {"older_than_hours": []},
            {"older_than_hours": {"x": 1}},
            {"older_than_hours": "not-a-number"},
            {"keep_recent": []},
            {"keep_recent": {"x": 1}},
            {"keep_recent": "not-an-int"},
        ):
            st, _, _ = self._post_json("/api/tasks/archive-completed", bad_payload)
            self.assertEqual(st, 400, f"Expected 400 for archive-completed payload {bad_payload!r}")

    def test_wave3cb_quick_ask_double_followup_rollback_and_all_statuses_expired_cache(self) -> None:
        """Concurrent double follow-up busy timeouts restore Turn 1's active_gen; expired cache never returned on failed coalesced refresh."""
        # 1. Quick Ask concurrent double follow-up busy-timeout rollback
        repo = _init_repo(self.tmp / "ask-rollback-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="ask-rb", verify_cmd="", ship_mode="manual")
        thread = self.db.create_ask_thread(project_id=proj["id"], question="Turn 1?", backend="agy")
        tid = thread["id"]

        turn1_started = threading.Event()
        release_turn1 = threading.Event()

        class _SlowAskBackend(_StubBackend):
            def run_turn(self, **kwargs: Any) -> TurnResult:
                turn1_started.set()
                release_turn1.wait(timeout=5.0)
                return TurnResult(ok=True, session_id="s1", text="Turn 1 complete answer.")

        self.backends._map["agy"] = _SlowAskBackend("agy")
        self.assertTrue(self.runner.start_ask(tid, "Turn 1?", is_follow_up=False))
        self.assertTrue(turn1_started.wait(timeout=2.0))

        # Patch time.monotonic locally for follow-up busy-wait? Instead keep it fast by running 2 threads concurrently
        # while Turn 1 holds _ask_active past the 1.5s busy-wait window.
        results: list[bool] = []
        barrier = threading.Barrier(2)

        def _followup(q: str) -> None:
            barrier.wait()
            results.append(self.runner.start_ask(tid, q, is_follow_up=True))

        t_a = threading.Thread(target=_followup, args=("Follow-up A",))
        t_b = threading.Thread(target=_followup, args=("Follow-up B",))
        t_a.start()
        t_b.start()
        t_a.join(timeout=5.0)
        t_b.join(timeout=5.0)
        self.assertEqual(results, [False, False], "Both concurrent follow-ups should hit busy timeout")

        # Crucial assertion: _ask_gen[tid] must be restored to Turn 1's active generation (NOT bumped intermediate gen)
        with self.runner._ask_lock:
            self.assertEqual(self.runner._ask_gen.get(tid), self.runner._ask_active_gen.get(tid))

        # Release Turn 1 and verify it finalizes cleanly (not stranded in 'running')
        release_turn1.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = self.db.get_ask_thread(tid, include_messages=True)
            if cur and cur.get("status") != "running":
                break
            time.sleep(0.05)
        final_t = self.db.get_ask_thread(tid, include_messages=True)
        assert final_t is not None
        self.assertIn(final_t["status"], ("done", "stopped"))
        with self.runner._ask_lock:
            self.assertNotIn(tid, self.runner._ask_active_gen)

        # 2. BackendRegistry.all_statuses coalesced waiter must NOT return unchanged expired cache when leader fails
        reg = BackendRegistry(status_ttl_seconds=0.05)
        calls = {"n": 0}
        leader_entered = threading.Event()
        release_leader = threading.Event()

        class _FlakyStatusBackend(_StubBackend):
            def status(self) -> dict[str, Any]:
                calls["n"] += 1
                n = calls["n"]
                if n == 1:
                    return {"id": self.id, "version": "stale-v1", "installed": True, "authenticated": True}
                if n == 2:
                    leader_entered.set()
                    release_leader.wait(timeout=3.0)
                    raise RuntimeError("leader transient failure")
                return {"id": self.id, "version": "fresh-v3", "installed": True, "authenticated": True}

        flaky = _FlakyStatusBackend("agy")
        reg._map = {"agy": flaky}

        # Populate cache with stale-v1 and let it expire
        first = reg.all_statuses(force_refresh=False)
        self.assertEqual(first[0]["version"], "stale-v1")
        time.sleep(0.08)

        leader_err: list[Exception] = []
        waiter_res: list[list[dict[str, Any]]] = []

        def _leader() -> None:
            try:
                reg.all_statuses(force_refresh=False)
            except Exception as exc:
                leader_err.append(exc)

        def _waiter() -> None:
            waiter_res.append(reg.all_statuses(force_refresh=False))

        tl = threading.Thread(target=_leader)
        tl.start()
        self.assertTrue(leader_entered.wait(timeout=2.0))
        tw = threading.Thread(target=_waiter)
        tw.start()
        time.sleep(0.05)
        release_leader.set()
        tl.join(timeout=3.0)
        tw.join(timeout=3.0)

        self.assertEqual(len(leader_err), 1)
        self.assertEqual(len(waiter_res), 1)
        self.assertEqual(
            waiter_res[0][0]["version"],
            "fresh-v3",
            "Coalesced waiter must re-fetch instead of returning expired stale-v1 after leader failure",
        )


if __name__ == "__main__":
    unittest.main()
