"""Focused behavioral tests for Wave 2B: API/SSE/security hardening, SQLite retention, Insights accuracy, backend parity, and RAM-only ephemeral env."""

from __future__ import annotations

import base64
import inspect
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from workbench.server import git_ops as git_ops_mod
from workbench.server import insights as insights_mod
from workbench.server.api import WorkbenchApp, WorkbenchServer, _ThreadingTCPServer
from workbench.server.backends import (
    AgentBackend,
    BackendRegistry,
    ClaudeBackend,
    CodexBackend,
    TokenUsage,
    TurnResult,
)
from workbench.server.db import Database, EventQueue
from workbench.server.git_ops import create_pull_request, redact_secrets
from workbench.server.insights import InsightsService, compute_duration_seconds
from workbench.server.projects import clone_and_onboard_github, onboard_local_project, scan_local_repos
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


class _SimpleFakeBackend(AgentBackend):
    id = "agy"
    label = "Wave2B Fake"

    def __init__(self) -> None:
        self.received_extra_envs: list[dict[str, str] | None] = []
        self.next_usage = TokenUsage(input_tokens=1000, output_tokens=500, cache_read_tokens=200, thinking_tokens=100)
        self.fail_next = False
        self.model_list = [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}]

    def binary(self) -> str | None:
        return "/usr/bin/true"

    def status(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": True,
            "version": "1.0",
            "auth_detail": "ok",
            "binary": "/usr/bin/true",
            "models": self.model_list,
        }

    def list_models(self) -> list[dict[str, str]]:
        return self.model_list

    def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str = "",
        model: str = "",
        effort: str = "",
        json_schema: dict[str, Any] | None = None,
        read_only: bool = False,
        timeout_seconds: int = 1800,
        idle_timeout_seconds: int = 300,
        tool_idle_timeout_seconds: int = 720,
        active_tool_idle_timeout_seconds: int = 1500,
        on_event: Any = None,
        cancel_event: threading.Event | None = None,
        proc_holder: dict[str, Any] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> TurnResult:
        self.received_extra_envs.append(dict(extra_env) if extra_env else None)
        if self.fail_next:
            self.fail_next = False
            return TurnResult(ok=False, error="Simulated failure", usage=self.next_usage)
        if json_schema is not None:
            return TurnResult(
                ok=True,
                session_id="s-schema",
                structured={"clear": True, "title": "Clean Task", "plan_summary": "Do it", "questions": []},
                usage=self.next_usage,
            )
        if not read_only and (cwd / ".git").exists():
            (cwd / "change.txt").write_text("done\n")
            subprocess.run(["git", "-C", str(cwd), "add", "change.txt"], check=True)
            subprocess.run(["git", "-C", str(cwd), "commit", "-m", "add change", "--no-gpg-sign"], check=True, capture_output=True)
        return TurnResult(ok=True, session_id=session_id or "sess-1", text="Completed cleanly.", usage=self.next_usage)


class Wave2BHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-w2b-"))
        self.data_dir = self.tmp / "data"
        self.static_dir = self.tmp / "static"
        self.static_dir.mkdir(parents=True, exist_ok=True)
        (self.static_dir / "index.html").write_text("<!doctype html><html><body>OK</body></html>")
        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry()
        self.fake = _SimpleFakeBackend()
        self.backends._map["agy"] = self.fake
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

    def _req(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req_headers = {"Content-Type": "application/json"} if payload is not None else {}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(self.base + path, data=data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers.items()), err.read()

    def _wait_status(self, task_id: str, wanted: set[str], timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.db.get_task(task_id)
            if t and t["status"] in wanted:
                return t
            time.sleep(0.03)
        raise AssertionError(f"Task {task_id} did not reach {wanted}; last={self.db.get_task(task_id)}")

    # ------------------------------------------------------------------
    # 1. API, HTTP, SSE & Log Hygiene + Practical Security
    # ------------------------------------------------------------------

    def test_broken_pipe_silence_and_legacy_hooks_204(self) -> None:
        """Disconnects produce zero tracebacks; legacy hook routes return quiet 204."""
        # 1a. Legacy hook routes return 204 No Content
        st1, _, b1 = self._req("POST", "/api/hooks", {"hook": "Stop"})
        st2, _, b2 = self._req("POST", "/api/readings", {"temp": 1})
        st3, _, b3 = self._req("GET", "/api/profile")
        self.assertEqual((st1, b1), (204, b""))
        self.assertEqual((st2, b2), (204, b""))
        self.assertEqual((st3, b3), (204, b""))

        # 1b. _ThreadingTCPServer.handle_error silences client disconnect exceptions
        stderr_buf = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr_buf):
            try:
                raise BrokenPipeError("client gone")
            except BrokenPipeError:
                assert self.server._tcp is not None
                self.server._tcp.handle_error(None, ("127.0.0.1", 12345))
        self.assertEqual(stderr_buf.getvalue(), "")

        # 1c. Abrupt client disconnect during response does not emit a chained 500 or stderr traceback
        stderr_buf2 = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr_buf2):
            s = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
            s.sendall(b"GET /api/bootstrap HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            s.close()
            time.sleep(0.1)
        self.assertNotIn("Traceback", stderr_buf2.getvalue())

    def test_async_ship_and_release_return_202_promptly(self) -> None:
        """POST /api/tasks/<id>/ship and POST /api/projects/<id>/release return 202 without blocking HTTP threads."""
        repo = _init_repo(self.tmp / "async-ship-repo")
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="async-demo",
            verify_cmd="",
            deploy_cmd="sleep 0.2 && echo released",
            ship_mode="manual",
        )
        self.db.update_project(proj["id"], {"release_mode": "manual"})

        st, _, raw = self._req("POST", "/api/tasks", {"project_id": proj["id"], "prompt": "Create file", "skip_clarify": True})
        self.assertEqual(st, 201)
        tid = json.loads(raw)["task"]["id"]
        self._wait_status(tid, {"ready"})

        gate = threading.Event()
        orig_ship = self.runner.ship_task_sync

        def slow_ship(*args: Any, **kwargs: Any) -> dict[str, Any]:
            gate.wait(timeout=3.0)
            return orig_ship(*args, **kwargs)

        with mock.patch.object(self.runner, "ship_task_sync", side_effect=slow_ship):
            t0 = time.monotonic()
            st_ship, _, raw_ship = self._req("POST", f"/api/tasks/{tid}/ship", {"push": False, "run_deploy": False})
            elapsed = time.monotonic() - t0
            self.assertEqual(st_ship, 202)
            self.assertLess(elapsed, 0.8)
            self.assertTrue(json.loads(raw_ship)["shipping"])
            gate.set()
            self._wait_status(tid, {"shipped"})

        # Async release also returns 202 promptly
        rel_gate = threading.Event()
        rel_ran = threading.Event()

        def slow_release(*args: Any, **kwargs: Any) -> dict[str, Any]:
            rel_gate.wait(timeout=3.0)
            rel_ran.set()
            return {"ok": True, "released": True}

        with mock.patch.object(self.runner, "_trigger_release_locked", side_effect=slow_release):
            t0 = time.monotonic()
            st_rel, _, raw_rel = self._req("POST", f"/api/projects/{proj['id']}/release", {})
            elapsed = time.monotonic() - t0
            self.assertEqual(st_rel, 202)
            self.assertLess(elapsed, 0.8)
            self.assertTrue(json.loads(raw_rel)["releasing"])
            rel_gate.set()
            self.assertTrue(rel_ran.wait(timeout=3.0))

    def test_scan_local_repos_uses_bounded_git_timeouts(self) -> None:
        """scan_local_repos handles slow/timing-out git calls without hanging."""
        scan_root = self.tmp / "scan-root"
        repo = _init_repo(scan_root / "repo-a")
        self.assertTrue((repo / ".git").exists())

        seen_timeouts: list[Any] = []
        orig_run = subprocess.run

        def spy_run(*args: Any, **kwargs: Any) -> Any:
            if args and isinstance(args[0], list) and args[0] and args[0][0] == "git":
                seen_timeouts.append(kwargs.get("timeout"))
            return orig_run(*args, **kwargs)

        with mock.patch("subprocess.run", side_effect=spy_run):
            found = scan_local_repos(extra_roots=[scan_root])
        self.assertTrue(any(r["name"] == "repo-a" for r in found))
        self.assertTrue(seen_timeouts)
        self.assertTrue(all(isinstance(t, (int, float)) and 0 < t <= 10 for t in seen_timeouts))

    def test_sse_last_event_id_replay_and_priority_queue(self) -> None:
        """SSE emits `id: <seq>` and replays missed events on `Last-Event-ID`; EventQueue prioritizes state transitions."""
        # 1. EventQueue drops stream.delta under pressure while preserving task.updated / questions.created / project.updated
        q = EventQueue(maxsize=4)
        for i in range(4):
            q.put_nowait({"seq": 0, "kind": "stream.delta", "payload": {"i": i}})
        q.put_nowait({"seq": 10, "kind": "task.updated", "payload": {"status": "ready"}})
        q.put_nowait({"seq": 11, "kind": "questions.created", "payload": {"count": 1}})
        q.put_nowait({"seq": 0, "kind": "project.updated", "payload": {"name": "demo"}})
        # Another droppable delta must NOT evict any of the priority events
        q.put_nowait({"seq": 0, "kind": "stream.delta", "payload": {"i": 999}})

        drained = [q.get(timeout=0.1) for _ in range(4)]
        kinds = [e["kind"] for e in drained]
        self.assertIn("task.updated", kinds)
        self.assertIn("questions.created", kinds)
        self.assertIn("project.updated", kinds)

        # 2. SSE replay with Last-Event-ID over HTTP
        ev1 = self.db.emit("task.updated", {"step": 1}, task_id="t1")
        ev2 = self.db.emit("task.updated", {"step": 2}, task_id="t1")
        ev3 = self.db.emit("questions.created", {"step": 3}, task_id="t1")

        req = urllib.request.Request(
            self.base + "/api/events",
            headers={"Last-Event-ID": str(ev1["seq"])},
        )
        lines: list[str] = []
        with urllib.request.urlopen(req, timeout=5) as resp:
            for _ in range(30):
                line = resp.readline().decode("utf-8", errors="replace")
                lines.append(line)
                if f"id: {ev3['seq']}" in "".join(lines) and "questions.created" in "".join(lines) and line == "\n":
                    break
        joined = "".join(lines)
        self.assertNotIn(f"id: {ev1['seq']}\n", joined)
        self.assertIn(f"id: {ev2['seq']}\n", joined)
        self.assertIn(f"id: {ev3['seq']}\n", joined)
        self.assertIn("event: questions.created\n", joined)

    def test_clone_path_traversal_rejected(self) -> None:
        """POST /api/projects/clone and clone_and_onboard_github reject traversal, separators, and flag injection."""
        for bad_name in ("../escape", "..", ".", "sub/dir", "sub\\dir", "a/../b"):
            with self.assertRaises(ValueError):
                clone_and_onboard_github(
                    self.db,
                    repo_url_or_slug="org/repo",
                    dest_parent=self.tmp / "projects",
                    name=bad_name,
                )
        with self.assertRaises(ValueError):
            clone_and_onboard_github(
                self.db,
                repo_url_or_slug="--upload-pack=evil",
                dest_parent=self.tmp / "projects",
            )
        st, _, raw = self._req("POST", "/api/projects/clone", {"repo": "org/repo", "name": "../../etc"})
        self.assertEqual(st, 400)
        self.assertIn("Invalid", json.loads(raw)["error"])

    def test_attachment_security_headers(self) -> None:
        """Attachments always send X-Content-Type-Options: nosniff and only allow inline for validated safe images."""
        real_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        st1, _, r1 = self._req(
            "POST",
            "/api/attachments",
            {"filename": "ok.png", "mime": "image/png", "data_base64": base64.b64encode(real_png).decode()},
        )
        self.assertEqual(st1, 201)
        aid_png = json.loads(r1)["attachment"]["id"]
        g1, h1, b1 = self._req("GET", f"/api/attachments/{aid_png}")
        self.assertEqual(g1, 200)
        self.assertEqual(b1, real_png)
        self.assertEqual(h1.get("X-Content-Type-Options"), "nosniff")
        self.assertTrue((h1.get("Content-Disposition") or "").startswith("inline;"))

        # SVG and spoofed PNG bytes must force Content-Disposition: attachment
        svg_bytes = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
        st2, _, r2 = self._req(
            "POST",
            "/api/attachments",
            {"filename": "xss.svg", "mime": "image/svg+xml", "data_base64": base64.b64encode(svg_bytes).decode()},
        )
        aid_svg = json.loads(r2)["attachment"]["id"]
        g2, h2, _ = self._req("GET", f"/api/attachments/{aid_svg}")
        self.assertEqual(g2, 200)
        self.assertEqual(h2.get("X-Content-Type-Options"), "nosniff")
        self.assertTrue((h2.get("Content-Disposition") or "").startswith("attachment;"))

        spoof_bytes = b"<html><script>alert(1)</script></html>"
        st3, _, r3 = self._req(
            "POST",
            "/api/attachments",
            {"filename": "fake.png", "mime": "image/png", "data_base64": base64.b64encode(spoof_bytes).decode()},
        )
        aid_spoof = json.loads(r3)["attachment"]["id"]
        g3, h3, _ = self._req("GET", f"/api/attachments/{aid_spoof}")
        self.assertEqual(g3, 200)
        self.assertEqual(h3.get("X-Content-Type-Options"), "nosniff")
        self.assertTrue((h3.get("Content-Disposition") or "").startswith("attachment;"))

    def test_csrf_origin_validation_and_tailscale_owner_guards(self) -> None:
        """Cross-origin browser POSTs are blocked (403); Tailscale non-owner guests are blocked on admin endpoints."""
        repo = _init_repo(self.tmp / "sec-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="sec-demo", verify_cmd="echo ok", ship_mode="manual")

        # 1. Cross-origin Origin rejected with 403
        st_evil, _, _ = self._req(
            "POST",
            "/api/settings",
            {"auto_clarify": False},
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(st_evil, 403)

        # Localhost and Tailscale origins allowed
        st_local, _, _ = self._req(
            "POST",
            "/api/settings",
            {"owner_logins": ["owner@example.com"]},
            headers={"Origin": f"http://127.0.0.1:{self.server.port}"},
        )
        self.assertEqual(st_local, 200)

        # 2. Non-owner Tailscale guest blocked on admin/privileged endpoints
        guest_hdr = {
            "Host": "box.tail1234.ts.net",
            "Tailscale-User-Login": "guest@example.com",
            "Origin": "https://box.tail1234.ts.net",
        }
        self.assertEqual(self._req("POST", "/api/settings", {"auto_clarify": False}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("POST", "/api/backends/agy/api-key", {"api_key": "x"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("POST", "/api/projects/onboard", {"path": str(repo)}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("POST", "/api/projects/clone", {"repo": "org/repo"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("PATCH", f"/api/projects/{proj['id']}", {"verify_cmd": "rm -rf /"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("PATCH", f"/api/projects/{proj['id']}", {"deploy_cmd": "bad"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("PATCH", f"/api/projects/{proj['id']}", {"path": "/tmp"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("PATCH", f"/api/projects/{proj['id']}", {"instructions": "Be concise"}, headers=guest_hdr)[0], 403)
        self.assertEqual(self._req("DELETE", f"/api/projects/{proj['id']}", headers=guest_hdr)[0], 403)

        # Guest CAN update non-privileged project fields (e.g. default_effort)
        self.assertEqual(self._req("PATCH", f"/api/projects/{proj['id']}", {"default_effort": "medium"}, headers=guest_hdr)[0], 200)

        # Configured owner over Tailscale keeps full access!
        owner_hdr = {
            "Host": "box.tail1234.ts.net",
            "Tailscale-User-Login": "owner@example.com",
            "Origin": "https://box.tail1234.ts.net",
        }
        self.assertEqual(self._req("PATCH", f"/api/projects/{proj['id']}", {"verify_cmd": "echo safe"}, headers=owner_hdr)[0], 200)
        self.assertEqual(self._req("POST", "/api/settings", {"auto_clarify": True}, headers=owner_hdr)[0], 200)

    def test_secret_patterns_and_pr_fallback_redaction(self) -> None:
        """_SECRET_PATTERNS catches env-var assignments, PEM, age keys, JWTs, URL creds; create_pull_request redacts fallback body."""
        sample = "\n".join(
            [
                "GEMINI_API_KEY=AIzaSyNotRealKey123456789012345678",
                "MY_CUSTOM_API_KEY=super_secret_custom_key_val",
                "DB_PASSWORD=p4ssw0rd_value_99",
                "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI_K7MDENG_bPxRfiCY",
                "SERVICE_TOKEN=tok_secret_value_abc123",
                "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ",
                "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
                "postgres://admin:verysecretpass@db.internal:5432/prod",
                "-----BEGIN OPENSSH PRIVATE KEY-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A\n-----END OPENSSH PRIVATE KEY-----",
                "input_tokens=200000",
            ]
        )
        redacted = redact_secrets(sample)
        for leak in (
            "super_secret_custom_key_val",
            "p4ssw0rd_value_99",
            "wJalrXUtnFEMI_K7MDENG_bPxRfiCY",
            "tok_secret_value_abc123",
            "AGE-SECRET-KEY-1QQQQ",
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "verysecretpass",
            "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A",
        ):
            self.assertNotIn(leak, redacted)
        # Ensure normal token count fields are NOT corrupted
        self.assertIn("input_tokens=200000", redacted)

        # create_pull_request redacts fallback body built from git commit subjects
        repo = _init_repo(self.tmp / "pr-redact-repo")
        (repo / "f.txt").write_text("x\n")
        subprocess.run(["git", "-C", str(repo), "add", "f.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "commit", "-m", "Configure DB_PASSWORD=leakme_commit_secret", "--no-gpg-sign"],
            check=True,
            capture_output=True,
        )
        captured_cmd: list[str] = []

        def fake_subproc(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd and Path(cmd[0]).name == "gh":
                if "view" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="not found")
                captured_cmd.extend(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/org/repo/pull/7\n", stderr="")
            if cmd and cmd[0] == "git" and "push" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd and cmd[0] == "git" and "log" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="- Configure DB_PASSWORD=leakme_commit_secret\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch("shutil.which", return_value="/usr/bin/gh"), mock.patch("subprocess.run", side_effect=fake_subproc):
            res = create_pull_request(
                repo=repo,
                wt_dir=repo,
                branch="wb/test",
                default_branch="main",
                title="Fix config",
                body="",
            )
        self.assertTrue(res["ok"])
        body_idx = captured_cmd.index("--body") + 1
        pr_body_sent = captured_cmd[body_idx]
        self.assertNotIn("leakme_commit_secret", pr_body_sent)
        self.assertIn("[REDACTED]", pr_body_sent)

    # ------------------------------------------------------------------
    # 2. SQLite Performance, Indexes, Attachment Cleanup & Event Retention
    # ------------------------------------------------------------------

    def test_db_pragmas_indexes_attachment_cleanup_and_no_project_updated_bloat(self) -> None:
        """PRAGMA synchronous=NORMAL, missing indexes exist, delete_task cleans attachment files, and project.updated skips SQLite."""
        sync_val = self.db.query_one("PRAGMA synchronous")
        jmode = self.db.query_one("PRAGMA journal_mode")
        self.assertEqual(list(sync_val.values())[0], 1)  # NORMAL == 1
        self.assertEqual(str(list(jmode.values())[0]).lower(), "wal")

        task_idxs = {r["name"] for r in self.db.query_all("PRAGMA index_list(tasks)")}
        att_idxs = {r["name"] for r in self.db.query_all("PRAGMA index_list(attachments)")}
        self.assertIn("idx_tasks_parent", task_idxs)
        self.assertIn("idx_attachments_task", att_idxs)

        # update_project broadcasts live to SSE without inserting into SQLite events table
        repo = _init_repo(self.tmp / "db-proj")
        proj = onboard_local_project(self.db, path=str(repo), name="db-proj", verify_cmd="", ship_mode="manual")
        q = EventQueue(maxsize=32)
        self.db.subscribe(q)
        try:
            before_cnt = int(self.db.query_one("SELECT COUNT(*) AS c FROM events WHERE kind = 'project.updated'")["c"])
            self.db.update_project(proj["id"], {"instructions": "Updated"})
            after_cnt = int(self.db.query_one("SELECT COUNT(*) AS c FROM events WHERE kind = 'project.updated'")["c"])
            self.assertEqual(before_cnt, 0)
            self.assertEqual(after_cnt, 0)
            live_ev = q.get(timeout=0.5)
            self.assertEqual(live_ev["kind"], "project.updated")
        finally:
            self.db.unsubscribe(q)

        # delete_task deletes unshared attachment files on disk, while preserving files shared with another task
        t1 = self.db.create_task(project_id=proj["id"], prompt="Task 1")
        att_only = self.db.save_attachment(
            attachments_dir=self.app.attachments_dir,
            filename="only.txt",
            mime="text/plain",
            data=b"private",
            task_id=t1["id"],
        )
        att_shared = self.db.save_attachment(
            attachments_dir=self.app.attachments_dir,
            filename="shared.txt",
            mime="text/plain",
            data=b"shared",
            task_id=t1["id"],
        )
        t2 = self.db.create_task(project_id=proj["id"], prompt="Task 2", attachment_ids=[att_shared["id"]])
        self.assertTrue(Path(att_only["path"]).is_file())
        self.assertTrue(Path(att_shared["path"]).is_file())

        self.db.delete_task(t1["id"])
        self.assertFalse(Path(att_only["path"]).exists())
        self.assertTrue(Path(att_shared["path"]).is_file())
        self.assertEqual(self.db.list_attachments(t1["id"]), [])

        self.db.delete_task(t2["id"])
        self.assertFalse(Path(att_shared["path"]).exists())

    def test_db_per_task_and_age_aware_event_pruning(self) -> None:
        """prune_events caps verbose tool rows per task and prunes archived old tasks before recent active tasks."""
        repo = _init_repo(self.tmp / "prune-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="prune-demo", verify_cmd="", ship_mode="manual")
        t_old = self.db.create_task(project_id=proj["id"], prompt="Old archived task")
        t_recent = self.db.create_task(project_id=proj["id"], prompt="Recent running task")
        old_ts = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.db.execute("UPDATE tasks SET status = 'shipped', archived = 1, updated_at = ? WHERE id = ?", (old_ts, t_old["id"]))
        self.db.update_task(t_recent["id"], {"status": "running"})

        for i in range(40):
            self.db.emit("stream.tool", {"name": "shell", "i": i}, task_id=t_old["id"], project_id=proj["id"])
        for i in range(25):
            self.db.emit("stream.tool", {"name": "shell", "i": i}, task_id=t_recent["id"], project_id=proj["id"])

        # Per-task cap of 20 trims t_old (40->20) and t_recent (25->20); global cap of 50 prunes t_old first!
        self.db.prune_events(max_total_rows=50, max_tool_events_per_task=20)
        old_tools = int(
            self.db.query_one("SELECT COUNT(*) AS c FROM events WHERE task_id = ? AND kind = 'stream.tool'", (t_old["id"],))["c"]
        )
        recent_tools = int(
            self.db.query_one("SELECT COUNT(*) AS c FROM events WHERE task_id = ? AND kind = 'stream.tool'", (t_recent["id"],))["c"]
        )
        self.assertEqual(recent_tools, 20)
        self.assertLessEqual(old_tools, 20)
        total_events = int(self.db.query_one("SELECT COUNT(*) AS c FROM events")["c"])
        self.assertLessEqual(total_events, 50)

    # ------------------------------------------------------------------
    # 3. Insights Accuracy, Resolved Model, Quick Ask Usage & Backend Parity
    # ------------------------------------------------------------------

    def test_insights_resolved_model_quick_ask_swarm_non_double_count_active_duration_and_ordering(self) -> None:
        """Tasks record resolved model; Quick Ask records usage; Swarm parents don't double-count; active duration excludes idle wait; analytics queries by date without 500-row truncation."""
        repo = _init_repo(self.tmp / "ins-repo")
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="ins-proj",
            verify_cmd="",
            ship_mode="manual",
            default_model="gemini-4-neon-high",
        )

        # 1. Task created with empty model records resolved model onto tasks.model when it starts running
        st, _, raw = self._req("POST", "/api/tasks", {"project_id": proj["id"], "prompt": "Test model resolution", "skip_clarify": True})
        self.assertEqual(st, 201)
        tid = json.loads(raw)["task"]["id"]
        finished_task = self._wait_status(tid, {"ready"})
        self.assertEqual(finished_task["model"], "gemini-4-neon-high")

        # 2. Quick Ask records token usage on ask_threads & ask_messages and surfaces in /api/insights
        ask_thread = self.db.create_ask_thread(project_id=proj["id"], question="How does routing work?")
        self.runner.start_ask(ask_thread["id"], "How does routing work?")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = self.db.get_ask_thread(ask_thread["id"], include_messages=True)
            if cur and cur["status"] == "done":
                break
            time.sleep(0.03)
        cur_ask = self.db.get_ask_thread(ask_thread["id"], include_messages=True)
        self.assertIsNotNone(cur_ask)
        assert cur_ask is not None
        self.assertEqual(cur_ask["status"], "done")
        self.assertEqual(cur_ask["input_tokens"], 1000)
        self.assertEqual(cur_ask["output_tokens"], 500)
        self.assertEqual(cur_ask["model"], "gemini-4-neon-high")
        asst_msgs = [m for m in cur_ask["messages"] if m["role"] == "assistant"]
        self.assertEqual(asst_msgs[-1]["input_tokens"], 1000)

        # 3. Swarm parent wrapper + 2 child workers -> total_runs excludes parent wrapper and doesn't double-count duration
        parent = self.db.create_task(project_id=proj["id"], title="Parent Mission", prompt="Big goal", model="gemini-4-neon-high")
        c1 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Worker 1", prompt="Part 1", model="gemini-4-neon-high")
        c2 = self.db.create_task(project_id=proj["id"], parent_task_id=parent["id"], title="Worker 2", prompt="Part 2", model="gemini-4-neon-high")
        self.db.update_task(parent["id"], {"status": "shipped", "active_seconds": 1000.0, "active_since": ""})
        self.db.update_task(c1["id"], {"status": "shipped", "active_seconds": 120.0, "active_since": "", "input_tokens": 50000, "output_tokens": 10000})
        self.db.update_task(c2["id"], {"status": "shipped", "active_seconds": 180.0, "active_since": "", "input_tokens": 50000, "output_tokens": 10000})

        # 4. Active duration excludes overnight idle wait in needs_input / ready
        t_wait = self.db.create_task(project_id=proj["id"], title="Overnight Pause", prompt="Pause test", model="gemini-4-neon-high")
        t_start = "2026-12-24T22:00:00Z"
        t_finish = "2026-12-25T10:00:00Z"  # 12 hours wall clock!
        self.db.update_task(
            t_wait["id"],
            {
                "status": "shipped",
                "started_at": t_start,
                "finished_at": t_finish,
                "active_seconds": 95.0,
                "active_since": "",
            },
        )
        wait_row = self.db.get_task(t_wait["id"])
        assert wait_row is not None
        self.assertAlmostEqual(compute_duration_seconds(wait_row), 95.0, places=1)

        # Verify automatic active_seconds accumulation across running -> needs_input -> running -> ready
        t_auto = self.db.create_task(project_id=proj["id"], title="Auto Clock", prompt="Clock", model="gemini-4-neon-high")
        self.db.update_task(t_auto["id"], {"status": "running"})
        # Backdate active_since by 40s to simulate 40s of active work without sleeping
        forty_ago = (datetime.now(timezone.utc) - timedelta(seconds=40)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.db.execute("UPDATE tasks SET active_since = ? WHERE id = ?", (forty_ago, t_auto["id"]))
        self.db.update_task(t_auto["id"], {"status": "needs_input"})
        paused = self.db.get_task(t_auto["id"])
        assert paused is not None
        self.assertEqual(paused["active_since"], "")
        self.assertGreaterEqual(float(paused["active_seconds"]), 39.0)
        self.assertLess(float(paused["active_seconds"]), 50.0)

        ins = InsightsService(self.db, self.backends)
        analytics = ins.get_analytics(days=30, project_id=proj["id"])
        summary = analytics["summary"]
        # Tasks in proj: finished_task, c1, c2, t_wait, t_auto = 5 runs (parent excluded -> swarm_missions == 1)
        self.assertEqual(summary["total_runs"], 5)
        self.assertEqual(summary["swarm_missions"], 1)
        self.assertEqual(summary["quick_ask_threads"], 1)
        self.assertEqual(summary["quick_ask_tokens"], 1800)  # 1000 + 200 cache + 500 out + 100 think
        self.assertEqual(analytics["quick_ask"]["threads"], 1)
        self.assertEqual(analytics["quick_ask"]["total_tokens"], 1800)
        sprint_ids = {s["id"] for s in analytics["sprints"]}
        self.assertNotIn(parent["id"], sprint_ids)
        self.assertIn(c1["id"], sprint_ids)
        self.assertIn(c2["id"], sprint_ids)

        # 5. Date-ordered SQL query prevents >500 older status-prioritized tasks from hiding a recent archived task
        old_iso = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        with self.db.tx() as conn:
            for i in range(510):
                conn.execute(
                    """
                    INSERT INTO tasks (id, project_id, title, prompt, mode, status, backend, model, created_at, updated_at, archived)
                    VALUES (?, ?, ?, 'old', 'ship', 'ready', 'agy', 'gemini-4-neon-high', ?, ?, 0)
                    """,
                    (f"task_old_{i}", proj["id"], f"Old {i}", old_iso, old_iso),
                )
        recent_arch = self.db.create_task(project_id=proj["id"], title="Recent Archived", prompt="Recent", model="gemini-4-neon-high")
        self.db.update_task(recent_arch["id"], {"status": "shipped", "archived": 1})
        recent_analytics = ins.get_analytics(days=7, project_id=proj["id"])
        recent_ids = {s["id"] for s in recent_analytics["sprints"]}
        self.assertIn(recent_arch["id"], recent_ids)

    def test_claude_and_codex_backend_stream_parity(self) -> None:
        """ClaudeBackend emits tool DONE on tool_result; CodexBackend does not duplicate agent_message across item.updated/completed."""
        # 1. ClaudeBackend tool_use -> tool_result emits DONE with output & error handling
        fake_claude = self.tmp / "fake_claude.py"
        fake_claude.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "_ = sys.stdin.read()\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'cl-1','model':'claude-sonnet-4'}))\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','id':'tu_1','name':'Bash','input':{'command':'ls'}}]}}))\n"
            "print(json.dumps({'type':'user','message':{'content':[{'type':'tool_result','tool_use_id':'tu_1','content':[{'type':'text','text':'file.py'}],'is_error':False}]}}))\n"
            "print(json.dumps({'type':'result','result':'All done','usage':{'input_tokens':10,'output_tokens':5}}))\n"
        )
        fake_claude.chmod(0o755)
        cb = ClaudeBackend()
        cb.binary = lambda: str(fake_claude)  # type: ignore[method-assign]
        c_events: list[dict[str, Any]] = []
        cres = cb.run_turn(cwd=self.tmp, prompt="check", on_event=c_events.append)
        self.assertTrue(cres.ok)
        done_tools = [e for e in c_events if e.get("type") == "tool" and e.get("state") == "DONE"]
        self.assertEqual(len(done_tools), 1)
        self.assertEqual(done_tools[0]["name"], "Bash")
        self.assertEqual(done_tools[0]["output"], "file.py")
        self.assertIsNone(done_tools[0]["error"])
        init_evs = [e for e in c_events if e.get("type") == "init"]
        self.assertEqual(init_evs[0].get("model"), "claude-sonnet-4")

        # 2. CodexBackend deduplicates agent_message across item.updated and item.completed
        fake_codex = self.tmp / "fake_codex.py"
        fake_codex.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "_ = sys.stdin.read()\n"
            "print(json.dumps({'type':'thread.started','thread_id':'cx-1'}))\n"
            "print(json.dumps({'type':'item.updated','item':{'id':'m1','type':'agent_message','text':'Hello '}}))\n"
            "print(json.dumps({'type':'item.updated','item':{'id':'m1','type':'agent_message','text':'Hello world'}}))\n"
            "print(json.dumps({'type':'item.completed','item':{'id':'m1','type':'agent_message','text':'Hello world'}}))\n"
            "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':20,'output_tokens':10}}))\n"
        )
        fake_codex.chmod(0o755)
        xb = CodexBackend()
        xb.binary = lambda: str(fake_codex)  # type: ignore[method-assign]
        x_events: list[dict[str, Any]] = []
        xres = xb.run_turn(cwd=self.tmp, prompt="say hi", on_event=x_events.append)
        self.assertTrue(xres.ok)
        self.assertEqual(xres.text, "Hello world")
        streamed = "".join(e["delta"] for e in x_events if e.get("type") == "text_delta")
        self.assertEqual(streamed, "Hello world")

    def test_autofix_verification_timeouts_bumped(self) -> None:
        """_verify_worktree_with_autofix uses 1500s default verify_cmd timeout and 1800s autofix turn timeout."""
        sig = inspect.signature(self.runner._verify_worktree_with_autofix)
        self.assertEqual(sig.parameters["timeout_seconds"].default, 1500)
        src = inspect.getsource(self.runner._verify_worktree_with_autofix)
        self.assertIn("timeout_seconds=1800", src)

    # ------------------------------------------------------------------
    # 4. RAM-Only Ephemeral Run Env Lifecycle & Wiping
    # ------------------------------------------------------------------

    def test_ephemeral_env_ram_only_lifecycle_and_wiping(self) -> None:
        """ephemeral_env is passed ONLY to that task's agent, never persisted to SQLite or SSE, and wiped on finish/fail/stop."""
        repo = _init_repo(self.tmp / "ephem-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="ephem-demo", verify_cmd="", ship_mode="manual")

        sse_q = EventQueue(maxsize=128)
        self.db.subscribe(sse_q)
        secret_val = "ULTRA_SECRET_RAM_ONLY_VALUE_987654"
        try:
            st, _, raw = self._req(
                "POST",
                "/api/tasks",
                {
                    "project_id": proj["id"],
                    "prompt": "Use ephemeral secret",
                    "skip_clarify": True,
                    "ephemeral_env": {"RUN_ONLY_TOKEN": secret_val},
                },
            )
            self.assertEqual(st, 201)
            tid = json.loads(raw)["task"]["id"]
            self._wait_status(tid, {"ready"})

            # Passed to the agent turn
            self.assertTrue(
                any((e or {}).get("RUN_ONLY_TOKEN") == secret_val for e in self.fake.received_extra_envs),
                f"Expected ephemeral env in run_turn; got {self.fake.received_extra_envs}",
            )
            # Wiped from RAM immediately after finishing
            self.assertIsNone(self.runner._get_ephemeral_env(tid))

            # Never persisted to SQLite (check both main DB file and WAL file bytes)
            db_bytes = (self.data_dir / "workbench.db").read_bytes()
            wal_path = self.data_dir / "workbench.db-wal"
            if wal_path.is_file():
                db_bytes += wal_path.read_bytes()
            self.assertNotIn(secret_val.encode("utf-8"), db_bytes)

            # Never broadcast over SSE
            sse_blob = ""
            while sse_q.qsize() > 0:
                sse_blob += json.dumps(sse_q.get(timeout=0.05))
            self.assertNotIn(secret_val, sse_blob)

            # Subsequent task does NOT receive the previous task's ephemeral env
            self.fake.received_extra_envs.clear()
            st2, _, raw2 = self._req("POST", "/api/tasks", {"project_id": proj["id"], "prompt": "Second task", "skip_clarify": True})
            tid2 = json.loads(raw2)["task"]["id"]
            self._wait_status(tid2, {"ready"})
            self.assertTrue(all(e is None for e in self.fake.received_extra_envs))

            # Also wiped on failure and on stop_task
            self.fake.fail_next = True
            st3, _, raw3 = self._req(
                "POST",
                "/api/tasks",
                {
                    "project_id": proj["id"],
                    "prompt": "Fail task",
                    "skip_clarify": True,
                    "ephemeral_env": {"FAIL_SECRET": "wipe_on_fail"},
                },
            )
            tid3 = json.loads(raw3)["task"]["id"]
            self._wait_status(tid3, {"failed"})
            self.assertIsNone(self.runner._get_ephemeral_env(tid3))

            t_stop = self.db.create_task(project_id=proj["id"], prompt="Stop me")
            self.runner.set_ephemeral_env(t_stop["id"], {"STOP_SECRET": "wipe_on_stop"})
            self.assertEqual(self.runner._get_ephemeral_env(t_stop["id"]), {"STOP_SECRET": "wipe_on_stop"})
            self.runner.stop_task(t_stop["id"])
            self.assertIsNone(self.runner._get_ephemeral_env(t_stop["id"]))

            # Invalid env key rejected with 400
            st_bad, _, _ = self._req(
                "POST",
                "/api/tasks",
                {"project_id": proj["id"], "prompt": "Bad env", "ephemeral_env": {"BAD-KEY": "1"}},
            )
            self.assertEqual(st_bad, 400)
        finally:
            self.db.unsubscribe(sse_q)

    # ------------------------------------------------------------------
    # 5. Release Auto-Supersede, Stop in Wait States, & Stale Question Hygiene
    # ------------------------------------------------------------------

    def test_auto_supersede_swarm_release_tasks_on_release_and_green_checks(self) -> None:
        """Releasing cleanly or turning PR/branch checks green auto-closes stale swarm-release tasks (including archived)."""
        # Scenario A: Branch release PR turns green and deploys cleanly
        repo = _init_repo(self.tmp / "supersede-branch-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "app.txt").write_text("v2\n")
        subprocess.run(["git", "-C", str(repo), "add", "app.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add v2", "--no-gpg-sign"], check=True, capture_output=True)
        head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/dev", head_sha], check=True)
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", head_sha], check=True)

        proj = onboard_local_project(self.db, path=str(repo), name="jarbird-sim", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            proj["id"],
            {
                "default_branch": "dev",
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": "https://github.com/org/jarbird-sim/pull/42",
            },
        )

        # Stale swarm-release tasks across all 4 supersedable statuses (including archived needs_input)
        t_queued = self.db.create_task(project_id=proj["id"], title="Queued release fix", prompt="Fix CI", created_by="swarm-release")
        t_arch_input = self.db.create_task(project_id=proj["id"], title="Archived release fix", prompt="Fix CI", created_by="swarm-release")
        self.db.update_task(t_arch_input["id"], {"status": "needs_input", "archived": 1})
        self.db.add_questions(
            t_arch_input["id"],
            [{"question": "Which env var should be set?", "options": ["A", "B"], "recommended": "A"}],
            project_id=proj["id"],
        )
        t_approval = self.db.create_task(project_id=proj["id"], title="Plan release fix", prompt="Fix CI", created_by="swarm-release")
        self.db.update_task(t_approval["id"], {"status": "awaiting_approval"})
        t_ready = self.db.create_task(project_id=proj["id"], title="Ready release fix", prompt="Fix CI", created_by="swarm-release")
        self.db.update_task(t_ready["id"], {"status": "ready"})

        # Non-supersedable tasks: owner needs_input + actively running swarm-release task
        t_owner = self.db.create_task(project_id=proj["id"], title="Owner feature", prompt="Build feature", created_by="owner")
        self.db.update_task(t_owner["id"], {"status": "needs_input"})
        self.db.add_questions(
            t_owner["id"],
            [{"question": "Keep dark mode default?", "options": ["Yes", "No"], "recommended": "Yes"}],
            project_id=proj["id"],
        )
        t_running = self.db.create_task(project_id=proj["id"], title="Active release fix", prompt="Still working", created_by="swarm-release")
        self.db.update_task(t_running["id"], {"status": "running"})

        green_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "CLEAN",
            "checks_pending": [],
            "checks_failed": [],
            "checks_passed": [{"name": "CI"}],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add v2"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=green_pr),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": True}),
        ):
            self.runner.poll_releases_once()

        for tid in (t_queued["id"], t_arch_input["id"], t_approval["id"], t_ready["id"]):
            fresh = self.db.get_task(tid)
            assert fresh is not None
            self.assertEqual(fresh["status"], "stopped", f"Expected {tid} stopped")
            self.assertTrue(fresh["finished_at"], f"Expected finished_at set on {tid}")
            self.assertEqual(fresh["error"], "")
            sys_msgs = [m["content"] for m in self.db.list_messages(tid) if m["role"] == "system"]
            self.assertTrue(any("superseded" in m.lower() for m in sys_msgs), f"Missing superseded note on {tid}: {sys_msgs}")

        # Open question on archived swarm-release task was cleanly resolved by system
        qs_arch = self.db.list_questions(task_id=t_arch_input["id"])
        self.assertEqual(len(qs_arch), 1)
        self.assertTrue(qs_arch[0]["answer"])
        self.assertEqual(qs_arch[0]["answered_by"], "system")
        self.assertEqual(self.db.list_questions(task_id=t_arch_input["id"], only_open=True), [])

        # Owner task and actively running swarm-release task remain untouched
        self.assertEqual(self.db.get_task(t_owner["id"])["status"], "needs_input")
        self.assertEqual(len(self.db.list_questions(task_id=t_owner["id"], only_open=True)), 1)
        self.assertEqual(self.db.get_task(t_running["id"])["status"], "running")

        # Scenario B: Command release succeeds -> supersedes stale swarm-release task
        cmd_repo = _init_repo(self.tmp / "supersede-cmd-repo")
        cmd_head = subprocess.run(["git", "-C", str(cmd_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        cmd_proj = onboard_local_project(
            self.db,
            path=str(cmd_repo),
            name="cmd-release-sim",
            verify_cmd="",
            deploy_cmd="echo ok",
            ship_mode="auto_merge",
        )
        self.db.update_project(cmd_proj["id"], {"release_mode": "auto", "release_status": "releasing"})
        t_cmd_stale = self.db.create_task(project_id=cmd_proj["id"], title="Fix cmd release", prompt="Fix deploy", created_by="swarm-release")
        self.db.update_task(t_cmd_stale["id"], {"status": "needs_input"})
        self.db.add_questions(t_cmd_stale["id"], [{"question": "Retry deploy?"}], project_id=cmd_proj["id"])

        res_dir = self.data_dir / "release-results"
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / f"{cmd_proj['id']}.json").write_text(
            json.dumps({"ok": True, "commit": cmd_head, "finished_at": "2026-12-26T12:00:00.000000Z"}),
            encoding="utf-8",
        )
        self.runner.reconcile_command_releases()

        self.assertEqual(self.db.get_project(cmd_proj["id"])["release_status"], "released")
        self.assertEqual(self.db.get_task(t_cmd_stale["id"])["status"], "stopped")
        self.assertEqual(self.db.list_questions(task_id=t_cmd_stale["id"], only_open=True), [])

        # Scenario C: Integration branch checks turn green before opening release PR
        br_repo = _init_repo(self.tmp / "supersede-def-green-repo")
        br_proj = onboard_local_project(self.db, path=str(br_repo), name="def-green-sim", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            br_proj["id"],
            {"default_branch": "dev", "release_branch": "main", "release_mode": "auto", "release_status": "batching"},
        )
        t_def_stale = self.db.create_task(project_id=br_proj["id"], title="Fix dev checks", prompt="Fix dev", created_by="swarm-release")
        self.db.update_task(t_def_stale["id"], {"status": "needs_input"})
        self.db.add_questions(t_def_stale["id"], [{"question": "Skip flaky test?"}], project_id=br_proj["id"])

        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Fix"])),
            mock.patch.object(git_ops_mod, "inspect_branch_checks", return_value={"ok": True, "state": "success"}),
            mock.patch.object(self.runner._ops_pool, "submit"),
        ):
            self.runner.poll_releases_once()

        self.assertEqual(self.db.get_task(t_def_stale["id"])["status"], "stopped")
        self.assertEqual(self.db.list_questions(task_id=t_def_stale["id"], only_open=True), [])

    def test_stop_task_handles_needs_input_and_awaiting_approval(self) -> None:
        """Stopping tasks in needs_input or awaiting_approval transitions to stopped, sets finished_at, and clears open questions."""
        repo = _init_repo(self.tmp / "stop-wait-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="stop-wait-demo", verify_cmd="", ship_mode="manual")

        t_input = self.db.create_task(project_id=proj["id"], title="Waiting for answer", prompt="Need info")
        self.db.update_task(t_input["id"], {"status": "needs_input"})
        self.db.add_questions(
            t_input["id"],
            [{"question": "Which region?", "options": ["US", "EU"], "recommended": "US"}],
            project_id=proj["id"],
        )

        t_plan = self.db.create_task(project_id=proj["id"], title="Waiting for plan review", prompt="Make plan", mode="plan")
        self.db.update_task(t_plan["id"], {"status": "awaiting_approval", "plan_text": "1. Do X"})

        st1, _, b1 = self._req("POST", f"/api/tasks/{t_input['id']}/stop", {})
        self.assertEqual(st1, 200)
        self.assertTrue(json.loads(b1)["stopped"])
        fresh_input = self.db.get_task(t_input["id"])
        assert fresh_input is not None
        self.assertEqual(fresh_input["status"], "stopped")
        self.assertTrue(fresh_input["finished_at"])

        st2, _, b2 = self._req("POST", f"/api/tasks/{t_plan['id']}/stop", {})
        self.assertEqual(st2, 200)
        self.assertTrue(json.loads(b2)["stopped"])
        fresh_plan = self.db.get_task(t_plan["id"])
        assert fresh_plan is not None
        self.assertEqual(fresh_plan["status"], "stopped")
        self.assertTrue(fresh_plan["finished_at"])

        # Neither task surfaces open questions or needs_you_count anymore
        st_boot, _, raw_boot = self._req("GET", "/api/bootstrap")
        self.assertEqual(st_boot, 200)
        boot = json.loads(raw_boot)
        self.assertEqual(boot["open_questions"], [])
        proj_row = next(p for p in boot["projects"] if p["id"] == proj["id"])
        self.assertEqual(proj_row["needs_you_count"], 0)

    def test_archived_and_terminal_tasks_never_surface_open_questions(self) -> None:
        """Archived and terminal tasks never surface open questions and are excluded from default GET /api/tasks."""
        repo = _init_repo(self.tmp / "stale-q-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="stale-q-demo", verify_cmd="", ship_mode="manual")

        # 1. Live active needs_input task (should surface)
        t_live = self.db.create_task(project_id=proj["id"], title="Live question task", prompt="Ask me")
        self.db.update_task(t_live["id"], {"status": "needs_input"})
        self.db.add_questions(t_live["id"], [{"question": "Live question?"}], project_id=proj["id"])

        # 2. Archived needs_input task (must NOT surface anywhere)
        t_arch = self.db.create_task(project_id=proj["id"], title="Archived question task", prompt="Old ask")
        self.db.update_task(t_arch["id"], {"status": "needs_input", "archived": 1})
        self.db.add_questions(t_arch["id"], [{"question": "Archived stale question?"}], project_id=proj["id"])

        # 3. Terminal tasks with raw unanswered question rows (must NOT surface)
        terminal_ids: list[str] = []
        for term_status in ("stopped", "failed", "cancelled", "shipped"):
            t_term = self.db.create_task(project_id=proj["id"], title=f"Terminal {term_status}", prompt="Done")
            self.db.update_task(t_term["id"], {"status": term_status})
            self.db.add_questions(t_term["id"], [{"question": f"Stale {term_status} question?"}], project_id=proj["id"])
            terminal_ids.append(t_term["id"])

        # db.list_questions(only_open=True) returns ONLY the live non-archived task's question
        open_qs = self.db.list_questions(only_open=True)
        self.assertEqual([q["task_id"] for q in open_qs], [t_live["id"]])

        # db.list_tasks() defaults to include_archived=False
        default_tasks = self.db.list_tasks(project_id=proj["id"])
        default_ids = {t["id"] for t in default_tasks}
        self.assertIn(t_live["id"], default_ids)
        self.assertNotIn(t_arch["id"], default_ids)

        # GET /api/tasks excludes archived by default, and includes them when ?include_archived=1
        st_def, _, raw_def = self._req("GET", f"/api/tasks?project_id={proj['id']}")
        self.assertEqual(st_def, 200)
        api_default_ids = {t["id"] for t in json.loads(raw_def)["tasks"]}
        self.assertNotIn(t_arch["id"], api_default_ids)
        self.assertIn(t_live["id"], api_default_ids)

        st_inc, _, raw_inc = self._req("GET", f"/api/tasks?project_id={proj['id']}&include_archived=1")
        self.assertEqual(st_inc, 200)
        by_id = {t["id"]: t for t in json.loads(raw_inc)["tasks"]}
        self.assertIn(t_arch["id"], by_id)
        self.assertEqual(by_id[t_live["id"]]["open_questions"], 1)
        self.assertEqual(by_id[t_arch["id"]]["open_questions"], 0)
        for tid in terminal_ids:
            self.assertEqual(by_id[tid]["open_questions"], 0)

        # /api/bootstrap open_questions only contains t_live, and needs_you_count excludes archived
        st_boot, _, raw_boot = self._req("GET", "/api/bootstrap")
        self.assertEqual(st_boot, 200)
        boot = json.loads(raw_boot)
        self.assertEqual([q["task_id"] for q in boot["open_questions"]], [t_live["id"]])
        proj_row = next(p for p in boot["projects"] if p["id"] == proj["id"])
        self.assertEqual(proj_row["needs_you_count"], 1)


if __name__ == "__main__":
    unittest.main()
