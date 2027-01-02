"""End-to-end tests for Workbench server, runner, git ops, onboarding, and HTTP/SSE API."""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request
from pathlib import Path
from typing import Any

from workbench.server.api import WorkbenchApp, WorkbenchServer
from workbench.server.backends import AgentBackend, BackendRegistry, TokenUsage, TurnResult
from workbench.server.db import Database
from workbench.server.git_ops import redact_secrets
from workbench.server.projects import bootstrap_new_project, detect_project_info, detect_stack_and_commands, onboard_local_project
from workbench.server.runner import TaskRunner, _build_execute_prompt

TIER = "fast"


class FakeBackend(AgentBackend):
    """Deterministic fake CLI backend exercising clarify, question, code edit, and verify-fix."""

    id = "agy"
    label = "Fake Agy"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.ask_question_first = False
        self.fail_first_verify_edit = False

    def binary(self) -> str | None:
        return "/usr/bin/true"

    def status(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "installed": True,
            "authenticated": True,
            "version": "1.6.2-test",
            "auth_detail": "test",
            "binary": "/usr/bin/true",
            "models": [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}],
        }

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}]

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
        on_event=None,
        cancel_event=None,
        proc_holder=None,
    ) -> TurnResult:
        self.calls.append({"cwd": str(cwd), "prompt": prompt, "session_id": session_id, "read_only": read_only})
        sid = session_id or "conv-test-123"
        if on_event:
            on_event({"type": "init", "session_id": sid})

        if json_schema is not None:
            if self.ask_question_first:
                self.ask_question_first = False
                return TurnResult(
                    ok=True,
                    session_id=sid,
                    structured={
                        "clear": False,
                        "title": "Add greeting feature",
                        "plan_summary": "- Update hello.txt",
                        "questions": [
                            {
                                "question": "Which greeting language?",
                                "options": ["English", "Spanish"],
                                "recommended": "English",
                            }
                        ],
                    },
                    usage=TokenUsage(input_tokens=100, output_tokens=40),
                )
            return TurnResult(
                ok=True,
                session_id=sid,
                structured={
                    "clear": True,
                    "title": "Add greeting feature",
                    "plan_summary": "- Create hello.txt with greeting",
                    "questions": [],
                },
                usage=TokenUsage(input_tokens=100, output_tokens=30),
            )

        # Execution turn: actually write file and commit in worktree
        if on_event:
            on_event({"type": "text_delta", "delta": "Implementing greeting...", "state": "ACTIVE"})
            on_event(
                {
                    "type": "tool",
                    "state": "DONE",
                    "name": "write_file",
                    "parameters": {"path": "hello.txt"},
                    "output": "ok",
                    "duration_seconds": 0.1,
                }
            )
        if self.fail_first_verify_edit:
            self.fail_first_verify_edit = False
            (cwd / "hello.txt").write_text("BROKEN\n")
        else:
            (cwd / "hello.txt").write_text("Hello from Workbench!\n")
        subprocess.run(["git", "-C", str(cwd), "add", "hello.txt"], check=True)
        subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Add hello.txt", "--no-gpg-sign"], check=True)
        return TurnResult(
            ok=True,
            session_id=sid,
            text="Created hello.txt and committed cleanly.",
            usage=TokenUsage(input_tokens=500, output_tokens=120),
        )


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@workbench.local"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Workbench Test"], check=True)
    (path / "README.md").write_text("# Demo\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init", "--no-gpg-sign"], check=True, capture_output=True)
    return path


class WorkbenchEndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-test-"))
        self.data_dir = self.tmp / "data"
        self.static_dir = Path(__file__).resolve().parent.parent / "web" / "dist"
        self.db = Database(self.data_dir / "workbench.db")
        self.fake = FakeBackend()
        self.backends = BackendRegistry()
        self.backends._map["agy"] = self.fake
        self.runner = TaskRunner(self.db, self.backends, self.data_dir)
        self.app = WorkbenchApp(
            db=self.db,
            backends=self.backends,
            runner=self.runner,
            static_dir=self.static_dir,
            data_dir=self.data_dir,
            warmup_stt=False,
        )
        self.sock_path = self.tmp / "wb.sock"
        self.server = WorkbenchServer(self.app, host="127.0.0.1", port=0, unix_socket=self.sock_path)
        self.server.start()
        self.base = f"http://127.0.0.1:{self.server.port}"

    def tearDown(self) -> None:
        self.server.stop()

    def _get(self, path: str) -> dict[str, Any]:
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return json.loads(r.read())

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def _delete(self, path: str) -> dict[str, Any]:
        req = urllib.request.Request(self.base + path, method="DELETE")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def _wait_status(self, task_id: str, wanted: set[str], timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.db.get_task(task_id)
            if t and t["status"] in wanted:
                return t
            time.sleep(0.05)
        raise AssertionError(f"Task {task_id} did not reach {wanted}; last={self.db.get_task(task_id)}")

    def test_health_bootstrap_and_unix_socket(self) -> None:
        h = self._get("/api/health")
        self.assertTrue(h["ok"])
        boot = self._get("/api/bootstrap")
        self.assertIn("projects", boot)
        self.assertIn("backends", boot)

        # Verify Unix socket serves HTTP cleanly (used by Tailscale Serve)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(self.sock_path))
        s.sendall(b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nTailscale-User-Login: anis@example.com\r\nConnection: close\r\n\r\n")
        resp = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
        s.close()
        self.assertIn(b"200 OK", resp)
        self.assertIn(b"anis@example.com", resp)

    def test_full_clarify_answer_verify_autofix_and_ship(self) -> None:
        repo = _init_repo(self.tmp / "demo-repo")
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="demo",
            verify_cmd="grep -q 'Hello from Workbench!' hello.txt",
            ship_mode="manual",
        )
        self.fake.ask_question_first = True
        self.fake.fail_first_verify_edit = True

        created = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Add a greeting file", "mode": "ship"})
        tid = created["task"]["id"]

        # Should pause quickly on needs_input with 1 question
        t = self._wait_status(tid, {"needs_input"})
        qs = self.db.list_questions(task_id=tid, only_open=True)
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0]["recommended"], "English")

        # Answer question -> should run, fail verify once, auto-fix, pass verify, and land in ready
        self._post(f"/api/tasks/{tid}/answer", {"answers": {qs[0]["id"]: "English"}})
        t = self._wait_status(tid, {"ready"})
        self.assertIn("+1 -0", t["diff_summary"])

        # Inspect diff via API
        diff = self._get(f"/api/tasks/{tid}/diff")
        self.assertEqual(diff["files"][0]["path"], "hello.txt")
        self.assertIn("Hello from Workbench!", diff["diff"])

        # 1-click Ship -> dispatches asynchronously, merges cleanly into main & cleans worktree
        ship = self._post(f"/api/tasks/{tid}/ship", {"push": False, "run_deploy": False})
        self.assertTrue(ship["ok"])
        t2 = self._wait_status(tid, {"shipped"})
        self.assertEqual(t2["status"], "shipped")
        self.assertEqual((repo / "hello.txt").read_text(), "Hello from Workbench!\n")
        self.assertFalse(Path(t["worktree_path"]).exists())

    def test_bootstrap_new_project_and_attachments(self) -> None:
        proj = bootstrap_new_project(
            self.db,
            name="spark-app",
            description="A tiny demo service",
            template="python-api",
            dest_parent=self.tmp / "bootstrapped",
            create_github_repo=False,
        )
        pdir = Path(proj["path"])
        self.assertTrue((pdir / ".git").is_dir())
        self.assertTrue((pdir / "AGENTS.md").is_file())

        # Attachment upload & download
        payload = base64.b64encode(b"fake-png-bytes").decode("ascii")
        att = self._post("/api/attachments", {"filename": "shot.png", "mime": "image/png", "data_base64": payload})
        aid = att["attachment"]["id"]
        with urllib.request.urlopen(self.base + f"/api/attachments/{aid}", timeout=5) as r:
            self.assertEqual(r.read(), b"fake-png-bytes")

    def test_real_agy_stream_json_parser(self) -> None:
        from workbench.server.backends import AgyBackend

        fake_bin = self.tmp / "fake_agy.py"
        fake_bin.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "print(json.dumps({'event':'init','conversation_id':'agy-conv-99','init':{'cwd':'.','tools':['run_command']}}))\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-conv-99','step_index':1,'state':'ACTIVE','step_type':'agent_response','text_delta':'Hello '}}))\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-conv-99','step_index':2,'state':'ACTIVE','step_type':'tool','tool_name':'run_command','duration_seconds':None,'tool_info':{'name':'run_command','parameters':{'CommandLine':'ls'},'output':''}}}))\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-conv-99','step_index':2,'state':'DONE','step_type':'tool','tool_name':'run_command','duration_seconds':0.2,'tool_info':{'name':'run_command','parameters':{'CommandLine':'ls'},'output':'a.py\\n'}}}))\n"
            "print(json.dumps({'event':'result','result':{'conversation_id':'agy-conv-99','status':'SUCCESS','response':'Hello world','structured_output':{'clear':True,'title':'T','plan_summary':'P','questions':[]},'duration_seconds':1.1,'num_turns':1,'usage':{'input_tokens':120,'output_tokens':45,'thinking_tokens':10,'cache_read_tokens':80}}}))\n"
        )
        fake_bin.chmod(0o755)
        b = AgyBackend()
        b.binary = lambda: str(fake_bin)  # type: ignore[method-assign]
        events: list[dict[str, Any]] = []
        res = b.run_turn(cwd=self.tmp, prompt="hi", json_schema={"type": "object"}, on_event=events.append)
        self.assertTrue(res.ok)
        self.assertEqual(res.session_id, "agy-conv-99")
        self.assertEqual(res.text, "Hello world")
        self.assertEqual(res.structured["clear"], True)
        self.assertEqual(res.usage.input_tokens, 120)
        self.assertEqual(res.usage.thinking_tokens, 10)
        tool_events = [e for e in events if e["type"] == "tool" and e["name"] == "run_command"]
        self.assertEqual(len(tool_events), 2)
        self.assertEqual(tool_events[0]["state"], "ACTIVE")
        self.assertNotIn("duration_seconds", tool_events[0])
        self.assertEqual(tool_events[1]["state"], "DONE")
        self.assertAlmostEqual(tool_events[1]["duration_seconds"], 0.2, places=2)

    def test_concurrent_merge_queue_and_conflict_auto_resolve(self) -> None:
        """Two concurrent tasks modify the SAME file; MergeQueue rebases and auto-resolves conflicts."""
        repo = _init_repo(self.tmp / "concurrent-repo")
        (repo / "shared.txt").write_text("line1\n")
        subprocess.run(["git", "-C", str(repo), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "add shared", "--no-gpg-sign"], check=True, capture_output=True)

        class ConflictBackend(AgentBackend):
            id = "agy"
            label = "Conflict Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "Conflict Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, session_id="sum", structured={"headline": "Merged cleanly", "what_changed": ["Updated shared file"], "why_it_matters": "Preserves both changes", "status_note": "Published"})
                if "git rebase conflict" in prompt:
                    # Resolve conflict cleanly preserving both edits and finish rebase
                    (cwd / "shared.txt").write_text("line1\nfrom-task-A\nfrom-task-B\n")
                    subprocess.run(["git", "-C", str(cwd), "add", "shared.txt"], check=True)
                    subprocess.run(
                        ["git", "-C", str(cwd), "rebase", "--continue"],
                        check=True,
                        env={**__import__("os").environ, "GIT_EDITOR": "true"},
                        capture_output=True,
                    )
                    return TurnResult(ok=True, session_id=session_id or "s", text="Resolved conflict cleanly.")
                tag = "from-task-A" if "TASK_A" in prompt else "from-task-B"
                (cwd / "shared.txt").write_text(f"line1\n{tag}\n")
                subprocess.run(["git", "-C", str(cwd), "add", "shared.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", f"edit {tag}", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id=session_id or "s", text=f"Applied {tag}")

        self.backends._map["agy"] = ConflictBackend()
        proj = onboard_local_project(self.db, path=str(repo), name="conc", verify_cmd="", ship_mode="manual")
        t1 = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "TASK_A", "skip_clarify": True})["task"]["id"]
        t2 = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "TASK_B", "skip_clarify": True})["task"]["id"]
        self._wait_status(t1, {"ready"})
        self._wait_status(t2, {"ready"})

        # Ship both concurrently (one will rebase cleanly, the second hits conflict -> auto-resolved!)
        r1 = self._post(f"/api/tasks/{t1}/ship", {"push": False, "run_deploy": False})
        r2 = self._post(f"/api/tasks/{t2}/ship", {"push": False, "run_deploy": False})
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self._wait_status(t1, {"shipped"})
        self._wait_status(t2, {"shipped"})
        final_text = (repo / "shared.txt").read_text()
        self.assertIn("from-task-A", final_text)
        self.assertIn("from-task-B", final_text)

    def test_adaptive_swarm_fanout_and_aggregation(self) -> None:
        """Large goal automatically fans out into 2 parallel workers and rolls up to parent mission."""
        repo = _init_repo(self.tmp / "swarm-repo")

        class SwarmFanoutBackend(AgentBackend):
            id = "agy"
            label = "Swarm Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "Swarm Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        session_id="parent-s",
                        structured={
                            "clear": True,
                            "title": "Build two independent modules",
                            "plan_summary": "- Module A\n- Module B",
                            "scope": "swarm",
                            "subtasks": [
                                {"title": "Build module A", "prompt": "Create a.txt"},
                                {"title": "Build module B", "prompt": "Create b.txt"},
                            ],
                            "questions": [],
                        },
                    )
                fname = "a.txt" if "a.txt" in prompt else "b.txt"
                (cwd / fname).write_text(f"content of {fname}\n")
                subprocess.run(["git", "-C", str(cwd), "add", fname], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", f"Add {fname}", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id=f"child-{fname}", text=f"Created {fname}")

        self.backends._map["agy"] = SwarmFanoutBackend()
        proj = onboard_local_project(self.db, path=str(repo), name="swarm-demo", verify_cmd="", ship_mode="auto_merge")
        parent_id = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Build module A and module B", "mode": "ship"})["task"]["id"]
        parent = self._wait_status(parent_id, {"shipped"}, timeout=15.0)
        self.assertEqual(parent["diff_summary"], "2/2 workers done")
        self.assertTrue((repo / "a.txt").is_file())
        self.assertTrue((repo / "b.txt").is_file())

    def test_secret_redaction_and_devenv_detection(self) -> None:
        """Secrets are redacted from PR text, and devenv.nix repos get devenv-wrapped verify commands."""
        raw = "Add wokey api key sk-ad72ca9106932a133eb11ec5b359321a password=supersecretvalue123 Bearer abcdefghijklmnopqrstuv"
        cleaned = redact_secrets(raw)
        self.assertNotIn("sk-ad72ca9106932a133eb11ec5b359321a", cleaned)
        self.assertNotIn("supersecretvalue123", cleaned)
        self.assertNotIn("abcdefghijklmnopqrstuv", cleaned)
        self.assertIn("[REDACTED_API_KEY]", cleaned)

        repo = _init_repo(self.tmp / "devenv-dotnet")
        (repo / "devenv.nix").write_text("{ pkgs, ... }: {}\n")
        (repo / "App.slnx").write_text("<Solution />\n")
        info = detect_stack_and_commands(repo)
        self.assertEqual(info["stack"], ".NET")
        self.assertTrue(info["verify_cmd"].startswith("devenv shell -- dotnet build App.slnx"))

    def test_autonomous_ci_watcher_self_heal_and_auto_merge(self) -> None:
        """auto_pr opens PR -> watches CI -> self-heals a CI failure -> auto-merges when green -> shipped."""
        repo = _init_repo(self.tmp / "ci-auto-repo")

        class CiHealBackend(AgentBackend):
            id = "agy"
            label = "CI Heal Fake"

            def __init__(self) -> None:
                self.turns = 0

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "CI Heal Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, session_id="sum-s", structured={"headline": "Done", "what_changed": ["Updated feature"], "why_it_matters": "Improves quality", "status_note": "Published"})
                self.turns += 1
                if "CI failed" in prompt:
                    (cwd / "feature.txt").write_text("fixed-for-ci\n")
                    subprocess.run(["git", "-C", str(cwd), "add", "feature.txt"], check=True)
                    subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Fix CI lint", "--no-gpg-sign"], check=True, capture_output=True)
                    return TurnResult(ok=True, session_id="ci-sess", text="Fixed the CI lint failure.")
                (cwd / "feature.txt").write_text("initial-draft\n")
                subprocess.run(["git", "-C", str(cwd), "add", "feature.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Add feature", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="ci-sess", text="Implemented feature cleanly.")

        fake_b = CiHealBackend()
        self.backends._map["agy"] = fake_b
        proj = onboard_local_project(self.db, path=str(repo), name="ci-demo", verify_cmd="", ship_mode="auto_pr")

        pr_state = {"stage": "fail_once", "merged": False}

        def fake_create_pr(**kwargs: Any) -> dict[str, Any]:
            # After self-heal commit is pushed, CI turns green
            if fake_b.turns >= 2:
                pr_state["stage"] = "green"
            return {"ok": True, "pr_url": "https://github.com/example/ci-demo/pull/42"}

        def fake_inspect_pr(cwd: Path, pr_ref: str) -> dict[str, Any]:
            if pr_state["merged"]:
                return {"ok": True, "state": "MERGED", "merge_state": "CLEAN", "checks_pending": [], "checks_failed": [], "checks_passed": ["Lint and tests"], "summary": "CI passed", "url": pr_ref}
            if pr_state["stage"] == "fail_once":
                return {
                    "ok": True,
                    "state": "OPEN",
                    "is_draft": False,
                    "merge_state": "UNSTABLE",
                    "checks_pending": [],
                    "checks_failed": [{"name": "Lint and tests", "details_url": "https://github.com/example/ci-demo/actions/runs/999", "run_id": "999"}],
                    "checks_passed": [],
                    "summary": "CI failed: Lint and tests",
                    "url": pr_ref,
                }
            return {
                "ok": True,
                "state": "OPEN",
                "is_draft": False,
                "merge_state": "CLEAN",
                "checks_pending": [],
                "checks_failed": [],
                "checks_passed": ["Lint and tests"],
                "summary": "CI passed (1 checks)",
                "url": pr_ref,
            }

        def fake_merge_pr(cwd: Path, pr_ref: str) -> dict[str, Any]:
            pr_state["merged"] = True
            return {"ok": True, "strategy": "merge"}

        with (
            mock.patch("workbench.server.git_ops.create_pull_request", side_effect=fake_create_pr),
            mock.patch("workbench.server.git_ops.inspect_pull_request", side_effect=fake_inspect_pr),
            mock.patch("workbench.server.git_ops.fetch_failed_run_logs", return_value="ERROR: whitespace lint failed"),
            mock.patch("workbench.server.git_ops.merge_pull_request", side_effect=fake_merge_pr),
        ):
            tid = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Add feature", "skip_clarify": True})["task"]["id"]
            # Background CIWatcher wakes on PR open, sees CI fail, self-heals via agent turn 2, sees CI pass, auto-merges!
            final = self._wait_status(tid, {"shipped"}, timeout=15.0)
            self.assertEqual(fake_b.turns, 2)
            self.assertTrue(pr_state["merged"])
            self.assertEqual(final["pr_url"], "https://github.com/example/ci-demo/pull/42")
            self.assertIn("CI passed", final["diff_summary"])

    def test_continual_learning_capture_and_propagation(self) -> None:
        """Task emitting a ```learning block persists it and injects it into subsequent tasks."""
        repo = _init_repo(self.tmp / "learn-repo")
        seen_prompts: list[str] = []

        class LearningBackend(AgentBackend):
            id = "agy"
            label = "Learning Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "Learning Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, session_id="sum-s", structured={"headline": "Done", "what_changed": ["Added file"], "why_it_matters": "Improves workflow", "status_note": "Published"})
                seen_prompts.append(prompt)
                idx = len(seen_prompts)
                (cwd / f"file{idx}.txt").write_text(f"v{idx}\n")
                subprocess.run(["git", "-C", str(cwd), "add", f"file{idx}.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", f"Add file{idx}", "--no-gpg-sign"], check=True, capture_output=True)
                if idx == 1:
                    return TurnResult(
                        ok=True,
                        session_id="s1",
                        text=(
                            "Done.\n```learning\n"
                            '{"learnings": [{"scope": "project", "rule": "Always run migrations via devenv shell before tests."}, '
                            '{"scope": "global", "rule": "Never mock the logger; use NullLogger."}]}\n```'
                        ),
                    )
                return TurnResult(ok=True, session_id="s2", text="Done cleanly.")

        self.backends._map["agy"] = LearningBackend()
        proj = onboard_local_project(self.db, path=str(repo), name="learn-demo", verify_cmd="", ship_mode="auto_merge")

        t1 = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Task 1", "skip_clarify": True})["task"]["id"]
        self._wait_status(t1, {"shipped"}, timeout=10.0)

        learnings = self._get("/api/learnings")["learnings"]
        rules = {item["rule"] for item in learnings}
        self.assertIn("Always run migrations via devenv shell before tests.", rules)
        self.assertIn("Never mock the logger; use NullLogger.", rules)

        t2 = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Task 2", "skip_clarify": True})["task"]["id"]
        self._wait_status(t2, {"shipped"}, timeout=10.0)
        self.assertGreaterEqual(len(seen_prompts), 2)
        self.assertIn("Always run migrations via devenv shell before tests.", seen_prompts[1])
        self.assertIn("Never mock the logger; use NullLogger.", seen_prompts[1])

    def test_repo_standards_and_progressive_disclosure_prompt(self) -> None:
        """Modernized repo standards, AGENTS.md consolidation, and prompt injection stay consistent."""
        repo_root = Path(__file__).resolve().parents[2]
        agents_md = repo_root / "AGENTS.md"
        self.assertTrue(agents_md.is_file())
        agents_lines = agents_md.read_text(encoding="utf-8").splitlines()
        self.assertLess(len(agents_lines), 100)
        agents_text = "\n".join(agents_lines)
        for heading in ("# nix-config", "## Commands", "## Stack", "## Boundaries", "## References"):
            self.assertIn(heading, agents_text)
        for removed in ("CLAUDE.md", ".claude", ".superpowers", ".agents/knowledge", ".agents/runtime", ".agents/artifacts"):
            self.assertFalse((repo_root / removed).exists(), f"{removed} should not exist")

        the_bar = (repo_root / "home/common/agent-skills/standards/the-bar.md").read_text(encoding="utf-8")
        for kept in ("### B1.", "### B14.", "### B17.", "### B20.", "### B21.", "### B22.", "### B23.", "### B24.", "### B25.", "### B26."):
            self.assertIn(kept, the_bar)

        stacks_dir = repo_root / "home/common/agent-skills/standards/stacks"
        for shard in ("dotnet.md", "node.md", "python.md", "typescript-react.md"):
            self.assertTrue((stacks_dir / shard).is_file())

        proj = onboard_local_project(self.db, path=str(repo_root), name="nix-config-self", verify_cmd="just swarm-test", ship_mode="manual")
        task = {"id": "t1", "title": "Check standards", "prompt": "Audit", "plan_text": ""}
        prompt = _build_execute_prompt(proj, task, self.db, answered_qa=[])
        self.assertIn("docs/standards/", prompt)
        self.assertIn("docs/guides/learnings.md", prompt)

    def test_layman_summary_and_smart_batched_release(self) -> None:
        """Dedicated layman translator persists jargon-free summary_json, and auto-release promotes dev -> main."""
        repo = _init_repo(self.tmp / "rel-repo")
        # Create dev branch ahead of main
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)

        class SummaryBackend(AgentBackend):
            id = "agy"
            label = "Summary Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "Summary Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None and "what_changed" in (json_schema.get("properties") or {}):
                    return TurnResult(
                        ok=True,
                        session_id="sum-s",
                        structured={
                            "headline": "Added customer invoice downloads to the billing page.",
                            "what_changed": ["Customers can download PDF receipts for every payment."],
                            "why_it_matters": "Eliminates manual support requests for receipts.",
                            "status_note": "Tested and ready for production.",
                        },
                    )
                (cwd / "invoice.txt").write_text("pdf support\n")
                subprocess.run(["git", "-C", str(cwd), "add", "invoice.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Add invoice PDF", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="eng-s", text="Committed 9f8e7d6 on wb/foo in worktree.")

        self.backends._map["agy"] = SummaryBackend()
        proj = onboard_local_project(self.db, path=str(repo), name="rel-demo", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(proj["id"], {"release_branch": "main", "release_mode": "auto"})
        self.runner._release_debounce_seconds = 0.0

        tid = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Add invoice PDF downloads", "skip_clarify": True})["task"]["id"]
        self._wait_status(tid, {"shipped"}, timeout=10.0)

        # Wait for async layman summary translation
        deadline = time.time() + 5.0
        summary_json = ""
        while time.time() < deadline:
            summary_json = self._get(f"/api/tasks/{tid}")["task"].get("summary_json", "")
            if summary_json:
                break
            time.sleep(0.1)
        self.assertTrue(summary_json)
        parsed = json.loads(summary_json)
        self.assertEqual(parsed["headline"], "Added customer invoice downloads to the billing page.")
        self.assertNotIn("worktree", summary_json.lower())

        # Trigger release poll -> local-only repo (no origin) promotes dev -> main straight to released without hanging in deploying!
        self.runner.poll_releases_once()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            p = self.db.get_project(proj["id"])
            if p and p["release_status"] == "released":
                break
            time.sleep(0.1)
        p = self.db.get_project(proj["id"])
        assert p is not None
        self.assertEqual(p["release_status"], "released")
        self.assertEqual(p["release_pending_count"], 0)

    def test_insights_and_quotas_api(self) -> None:
        """Usage & Insights endpoints return provider quotas, sprint durations, token metrics, and API-equivalent costs."""
        from unittest import mock
        from workbench.server import insights as insights_mod

        repo = _init_repo(self.tmp / "insights-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="insights-demo", verify_cmd="", ship_mode="manual")
        task = self.db.create_task(
            project_id=proj["id"],
            title="Optimize checkout speed",
            prompt="Make checkout faster",
            backend="agy",
            model="neon-high",
        )
        self.db.update_task(
            task["id"],
            {
                "status": "shipped",
                "started_at": "2026-12-23T01:00:00Z",
                "finished_at": "2026-12-23T01:05:30Z",
                "input_tokens": 200_000,
                "cache_read_tokens": 800_000,
                "output_tokens": 50_000,
                "thinking_tokens": 10_000,
                "cost_usd": 0.0,
            },
        )

        fake_agy = {
            "provider": "agy",
            "label": "Antigravity",
            "available": True,
            "error": "",
            "groups": [
                {
                    "id": "gemini",
                    "name": "Gemini Models",
                    "buckets": [
                        {"id": "g5", "name": "5-Hour", "window": "5h", "remaining_pct": 78.0, "used_pct": 22.0, "reset_time": "2026-12-23T06:00:00Z", "description": "short"},
                        {"id": "gw", "name": "Weekly", "window": "weekly", "remaining_pct": 91.5, "used_pct": 8.5, "reset_time": "2026-12-29T00:00:00Z", "description": "weekly"},
                    ],
                }
            ],
        }
        fake_claude = {"provider": "claude", "label": "Claude Code", "available": True, "error": "", "accounts": []}
        fake_codex = {"provider": "codex", "label": "Codex", "available": False, "error": "No Codex session logs found", "buckets": [], "credits": None, "account": "", "updated_at": ""}

        with (
            mock.patch.object(insights_mod, "_fetch_agy_quota", return_value=fake_agy),
            mock.patch.object(insights_mod, "_fetch_claude_quota", return_value=fake_claude),
            mock.patch.object(insights_mod, "_fetch_codex_quota", return_value=fake_codex),
        ):
            q_resp = self._get("/api/quotas?refresh=1")
            self.assertEqual(q_resp["agy"]["groups"][0]["buckets"][0]["remaining_pct"], 78.0)

            ins = self._get("/api/insights?days=30")
            summary = ins["analytics"]["summary"]
            self.assertEqual(summary["total_runs"], 1)
            self.assertEqual(summary["completed_runs"], 1)
            self.assertAlmostEqual(summary["avg_duration_seconds"], 330.0, places=1)
            # agy neon pricing ($2.00 in, $0.20 cache, $12.00 out+thinking):
            # (200k*2 + 800k*0.2 + 60k*12) / 1M = 0.40 + 0.16 + 0.72 = $1.28
            self.assertAlmostEqual(summary["estimated_cost_usd"], 1.28, places=2)
            self.assertAlmostEqual(summary["cache_hit_pct"], 80.0, places=1)
            self.assertEqual(len(ins["analytics"]["by_project"]), 1)
            self.assertEqual(ins["analytics"]["by_project"][0]["project_name"], "insights-demo")
            self.assertEqual(len(ins["analytics"]["by_model"]), 1)
            self.assertEqual(ins["analytics"]["sprints"][0]["id"], task["id"])

            # Task detail endpoint also includes enriched duration_seconds and estimated_cost_usd
            detail = self._get(f"/api/tasks/{task['id']}")["task"]
            self.assertAlmostEqual(detail["duration_seconds"], 330.0, places=1)
            self.assertAlmostEqual(detail["estimated_cost_usd"], 1.28, places=2)

    def test_auto_release_self_heals_and_resumes_without_manual_retry(self) -> None:
        """Auto-release PR CI failure enters 'healing' (not 'needs_attention'), spawns fix, then auto-merges when green."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod

        repo = _init_repo(self.tmp / "heal-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "app.txt").write_text("v2\n")
        subprocess.run(["git", "-C", str(repo), "add", "app.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add v2", "--no-gpg-sign"], check=True, capture_output=True)
        # Create a matching origin/dev ref so rev-parse origin/dev works offline
        head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/dev", head_sha], check=True)

        proj = onboard_local_project(self.db, path=str(repo), name="heal-demo", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            proj["id"],
            {
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": "https://github.com/org/heal-demo/pull/99",
            },
        )

        # 1. Failing check on release PR -> spawns swarm-release fix task and transitions to 'healing' (NOT needs_attention)
        failing_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "BLOCKED",
            "checks_pending": [],
            "checks_failed": [{"name": "Lint", "run_id": ""}],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add v2"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=failing_pr),
            mock.patch.object(self.runner, "enqueue") as mock_enq,
        ):
            self.runner.poll_releases_once()
            p = self.db.get_project(proj["id"])
            assert p is not None
            self.assertEqual(p["release_status"], "healing")
            self.assertEqual(mock_enq.call_count, 1)

        # 2. Once CI turns green on the PR (even while in 'healing'), poll_releases_once auto-merges -> 'deploying' -> 'released'!
        green_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "CLEAN",
            "checks_pending": [],
            "checks_failed": [],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add v2"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=green_pr),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": True}) as mock_merge,
        ):
            self.runner.poll_releases_once()
            p = self.db.get_project(proj["id"])
            assert p is not None
            self.assertEqual(p["release_status"], "deploying")
            self.assertEqual(p["release_pending_count"], 0)
            self.assertEqual(mock_merge.call_count, 1)

        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(
                git_ops_mod,
                "inspect_deploy_runs",
                return_value={
                    "ok": True,
                    "state": "success",
                    "run_id": "777",
                    "run_url": "https://github.com/org/heal-demo/actions/runs/777",
                    "workflow_name": "Deploy",
                },
            ),
        ):
            self.runner.poll_releases_once()
            p = self.db.get_project(proj["id"])
            assert p is not None
            self.assertEqual(p["release_status"], "released")
            self.assertEqual(p["release_pending_count"], 0)

    def test_ship_mode_auto_plan_approval(self) -> None:
        """Default ship mode pauses in awaiting_approval when triage sets needs_plan_approval=True, then runs on 1-click approve."""
        repo = _init_repo(self.tmp / "plan-approval-repo")

        class AutoPlanBackend(AgentBackend):
            id = "agy"
            label = "AutoPlan Fake"

            def __init__(self) -> None:
                self.triage_prompts: list[str] = []
                self.exec_turns = 0

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "AutoPlan Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None and "needs_plan_approval" in (json_schema.get("properties") or {}):
                    self.triage_prompts.append(prompt)
                    return TurnResult(
                        ok=True,
                        session_id="plan-triage-1",
                        structured={
                            "clear": True,
                            "needs_plan_approval": True,
                            "title": "Migrate billing schema safely",
                            "plan_summary": "- Back up existing tables\n- Run billing migration\n- Verify rollback path",
                            "scope": "single",
                            "subtasks": [],
                            "questions": [],
                        },
                        usage=TokenUsage(input_tokens=120, output_tokens=45),
                    )
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        session_id="sum-1",
                        structured={"headline": "Migrated billing schema.", "what_changed": ["Applied migration"], "why_it_matters": "Safer billing", "status_note": "Ready"},
                    )
                self.exec_turns += 1
                (cwd / "migration.sql").write_text("-- billing v2\n")
                subprocess.run(["git", "-C", str(cwd), "add", "migration.sql"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Add billing migration", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="plan-exec-1", text="Migration implemented cleanly.")

        fake_b = AutoPlanBackend()
        self.backends._map["agy"] = fake_b
        proj = onboard_local_project(self.db, path=str(repo), name="billing-demo", verify_cmd="", ship_mode="manual")

        created = self._post(
            "/api/tasks",
            {"project_id": proj["id"], "prompt": "Propose a plan first to migrate our billing schema", "mode": "ship"},
        )
        tid = created["task"]["id"]

        paused = self._wait_status(tid, {"awaiting_approval"}, timeout=10.0)
        self.assertEqual(paused["mode"], "ship")
        self.assertEqual(fake_b.exec_turns, 0)
        self.assertIn("Back up existing tables", paused["plan_text"])
        self.assertTrue(fake_b.triage_prompts and "needs_plan_approval" in fake_b.triage_prompts[0])
        msgs = self.db.list_messages(tid)
        self.assertTrue(any("### Proposed Plan" in m["content"] for m in msgs))

        # 1-click approve resumes and completes the implementation
        approve = self._post(f"/api/tasks/{tid}/approve", {})
        self.assertTrue(approve["ok"])
        ready = self._wait_status(tid, {"ready"}, timeout=10.0)
        self.assertEqual(fake_b.exec_turns, 1)
        self.assertIn("+1 -0", ready["diff_summary"])

    def test_task_archive_and_insights_preservation(self) -> None:
        """Task archiving endpoints toggle/bulk-archive cleanly, migrate legacy DBs, and preserve all Insights analytics."""
        import sqlite3
        from datetime import datetime, timedelta, timezone
        from workbench.server import insights as insights_mod

        # Verify safe ALTER TABLE migration on a legacy DB missing tasks.archived
        legacy_path = self.tmp / "legacy.db"
        conn = sqlite3.connect(str(legacy_path))
        conn.executescript(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE tasks (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
                prompt TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'ship', status TEXT NOT NULL DEFAULT 'shipped',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO projects (id, name, path, created_at, updated_at)
            VALUES ('p1', 'legacy', '/tmp/legacy', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO tasks (id, project_id, title, prompt, created_at, updated_at)
            VALUES ('t_leg', 'p1', 'Old task', 'Do stuff', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()
        migrated_db = Database(legacy_path)
        try:
            row = migrated_db.query_one("SELECT archived FROM tasks WHERE id = 't_leg'")
            self.assertIsNotNone(row)
            self.assertEqual(row["archived"], 0)
        finally:
            migrated_db.close()

        repo = _init_repo(self.tmp / "archive-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="archive-demo", verify_cmd="", ship_mode="manual")

        now = datetime.now(timezone.utc)
        old_ts = (now - timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
        recent_ts = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")

        t_old = self.db.create_task(project_id=proj["id"], title="Old published sprint", prompt="Old work", backend="agy", model="neon-high")
        self.db.update_task(
            t_old["id"],
            {
                "status": "shipped",
                "started_at": old_ts,
                "finished_at": old_ts,
                "input_tokens": 100_000,
                "output_tokens": 25_000,
            },
        )
        t_recent = self.db.create_task(project_id=proj["id"], title="Recent published sprint", prompt="Recent work", backend="agy", model="neon-high")
        self.db.update_task(
            t_recent["id"],
            {
                "status": "shipped",
                "started_at": recent_ts,
                "finished_at": recent_ts,
                "input_tokens": 150_000,
                "output_tokens": 30_000,
            },
        )
        t_ready = self.db.create_task(project_id=proj["id"], title="Still ready sprint", prompt="Ready work", backend="agy", model="neon-high")
        self.db.update_task(t_ready["id"], {"status": "ready"})

        # Toggle archive on single task (preserves updated_at)
        before_updated = self.db.get_task(t_recent["id"])["updated_at"]
        res1 = self._post(f"/api/tasks/{t_recent['id']}/archive", {})
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["archived"])
        self.assertEqual(res1["task"]["archived"], 1)
        self.assertEqual(res1["task"]["updated_at"], before_updated)

        # Explicitly unarchive
        res2 = self._post(f"/api/tasks/{t_recent['id']}/archive", {"archived": False})
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["archived"])
        self.assertEqual(res2["task"]["archived"], 0)

        # Archive only older-than-48h published tasks
        res_older = self._post("/api/tasks/archive-completed", {"project_id": proj["id"], "older_than_hours": 48})
        self.assertTrue(res_older["ok"])
        self.assertEqual(res_older["archived_count"], 1)
        self.assertEqual(res_older["task_ids"], [t_old["id"]])
        self.assertEqual(self.db.get_task(t_old["id"])["archived"], 1)
        self.assertEqual(self.db.get_task(t_recent["id"])["archived"], 0)
        self.assertEqual(self.db.get_task(t_ready["id"])["archived"], 0)

        # Archive all remaining completed tasks (leaves ready task untouched)
        res_all = self._post("/api/tasks/archive-completed", {"project_id": proj["id"]})
        self.assertTrue(res_all["ok"])
        self.assertEqual(res_all["archived_count"], 1)
        self.assertEqual(res_all["task_ids"], [t_recent["id"]])
        self.assertEqual(self.db.get_task(t_recent["id"])["archived"], 1)
        self.assertEqual(self.db.get_task(t_ready["id"])["archived"], 0)

        # Verify /api/insights still includes all archived tasks in analytics!
        empty_q = {"provider": "agy", "label": "Agy", "installed": False, "authenticated": False, "account": "", "groups": [], "error": ""}
        empty_c = {"provider": "claude", "label": "Claude", "installed": False, "authenticated": False, "accounts": [], "error": ""}
        empty_x = {"provider": "codex", "label": "Codex", "installed": False, "authenticated": False, "account": "", "buckets": [], "credits_balance": None, "last_seen_at": "", "error": ""}
        with (
            mock.patch.object(insights_mod, "_fetch_agy_quota", return_value=empty_q),
            mock.patch.object(insights_mod, "_fetch_claude_quota", return_value=empty_c),
            mock.patch.object(insights_mod, "_fetch_codex_quota", return_value=empty_x),
        ):
            ins = self._get(f"/api/insights?project_id={proj['id']}")
            summary = ins["analytics"]["summary"]
            self.assertEqual(summary["total_runs"], 3)
            self.assertEqual(summary["completed_runs"], 3)
            self.assertGreater(summary["estimated_cost_usd"], 0.0)
            sprint_ids = {s["id"] for s in ins["analytics"]["sprints"]}
            self.assertIn(t_old["id"], sprint_ids)
            self.assertIn(t_recent["id"], sprint_ids)

    def test_structured_plan_json_and_fast_readonly_plan_iteration(self) -> None:
        """Structured plan_json persists, tweaking in awaiting_approval runs read-only without a worktree, and approving executes."""
        from workbench.server.runner import CLARIFY_SCHEMA

        repo = _init_repo(self.tmp / "plan-iter-repo")

        class PlanIterBackend(AgentBackend):
            id = "agy"
            label = "Plan Iter Fake"

            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "Plan Iter Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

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
                on_event=None,
                cancel_event=None,
                proc_holder=None,
            ) -> TurnResult:
                self.calls.append(
                    {
                        "cwd": str(cwd),
                        "prompt": prompt,
                        "session_id": session_id,
                        "effort": effort,
                        "read_only": read_only,
                        "json_schema": json_schema,
                    }
                )
                if json_schema is not None and "plan" in (json_schema.get("properties") or {}):
                    if "also send email receipts" in prompt.lower():
                        return TurnResult(
                            ok=True,
                            session_id="rev-s",
                            structured={
                                "clear": True,
                                "title": "Add billing page with email receipts",
                                "plan_summary": "Add billing page with PDF downloads and email receipts.",
                                "plan": {
                                    "summary": "Add a customer billing page with PDF downloads and automatic email receipts.",
                                    "steps": [
                                        {
                                            "title": "Show payment history",
                                            "detail": "Display past charges clearly in the billing section.",
                                        },
                                        {
                                            "title": "Add receipt downloads and emails",
                                            "detail": "Let customers download PDF receipts and email a copy after each payment.",
                                        },
                                    ],
                                    "impact": "Customers can grab receipts anytime or find them right in their inbox.",
                                    "risks": ["Email delivery depends on your configured mail sender."],
                                },
                                "scope": "single",
                                "subtasks": [],
                                "questions": [],
                            },
                        )
                    return TurnResult(
                        ok=True,
                        session_id="plan-s",
                        structured={
                            "clear": True,
                            "title": "Add customer billing page",
                            "plan_summary": "Add billing page with receipt downloads.",
                            "plan": {
                                "summary": "Add a simple billing page where customers can view payments and download receipts.",
                                "steps": [
                                    {
                                        "title": "Show payment history",
                                        "detail": "List past charges with dates and amounts in one place.",
                                    },
                                    {
                                        "title": "Add receipt downloads",
                                        "detail": "Give every payment a one-click PDF receipt download button.",
                                    },
                                ],
                                "impact": "Customers can self-serve receipts without contacting support.",
                                "risks": [],
                            },
                            "scope": "single",
                            "subtasks": [],
                            "questions": [],
                        },
                    )
                if json_schema is not None and "what_changed" in (json_schema.get("properties") or {}):
                    return TurnResult(
                        ok=True,
                        session_id="sum-s",
                        structured={
                            "headline": "Added billing receipts and email confirmations.",
                            "what_changed": ["Added payment history and PDF receipt downloads."],
                            "why_it_matters": "Saves support time.",
                            "status_note": "Ready to publish.",
                        },
                    )

                # Execution turn in worktree after approval
                (cwd / "billing.txt").write_text("billing + email receipts\n")
                subprocess.run(["git", "-C", str(cwd), "add", "billing.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Add billing", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="exec-s", text="Implemented billing page and email receipts.")

        plan_backend = PlanIterBackend()
        self.backends._map["agy"] = plan_backend
        proj = onboard_local_project(self.db, path=str(repo), name="plan-demo", verify_cmd="", ship_mode="manual")

        # 1. Initial plan creation lands in awaiting_approval with structured plan_json and NO worktree
        created = self._post("/api/tasks", {"project_id": proj["id"], "prompt": "Add a billing page", "mode": "plan"})
        tid = created["task"]["id"]
        t1 = self._wait_status(tid, {"awaiting_approval"})
        self.assertEqual(t1["worktree_path"], "")
        self.assertFalse((self.runner.worktrees_root / proj["id"] / tid).exists())

        detail1 = self._get(f"/api/tasks/{tid}")["task"]
        self.assertTrue(detail1["plan_json"])
        parsed1 = json.loads(detail1["plan_json"])
        self.assertEqual(len(parsed1["steps"]), 2)
        self.assertEqual(parsed1["steps"][0]["title"], "Show payment history")
        self.assertIn("self-serve receipts", parsed1["impact"])
        self.assertIn("Show payment history", detail1["plan_text"])

        # 2. Send a follow-up tweak while awaiting_approval -> fast read-only plan revision, NO worktree!
        msg_resp = self._post(f"/api/tasks/{tid}/message", {"content": "Please also send email receipts automatically"})
        self.assertEqual(msg_resp.get("mode"), "plan_revision")

        deadline = time.monotonic() + 10.0
        detail2 = detail1
        while time.monotonic() < deadline:
            detail2 = self._get(f"/api/tasks/{tid}")["task"]
            if detail2["status"] == "awaiting_approval" and "email receipts" in detail2.get("plan_json", "").lower():
                break
            time.sleep(0.05)

        self.assertEqual(detail2["status"], "awaiting_approval")
        self.assertEqual(detail2["worktree_path"], "")
        self.assertFalse((self.runner.worktrees_root / proj["id"] / tid).exists())

        parsed2 = json.loads(detail2["plan_json"])
        self.assertIn("email receipts", parsed2["summary"].lower())
        self.assertEqual(parsed2["risks"], ["Email delivery depends on your configured mail sender."])
        self.assertIn("email receipts", detail2["plan_text"].lower())

        # Verify the revision call was fast, read-only, used CLARIFY_SCHEMA, and ran in repo (not a worktree)
        self.assertEqual(len(plan_backend.calls), 2)
        rev_call = plan_backend.calls[1]
        self.assertTrue(rev_call["read_only"])
        self.assertEqual(rev_call["json_schema"], CLARIFY_SCHEMA)
        self.assertEqual(rev_call["cwd"], str(repo.resolve()))
        self.assertIn(rev_call["effort"], ("low", "medium"))
        self.assertIn("also send email receipts", rev_call["prompt"].lower())

        # 3. Approve plan -> now creates worktree and runs execution with the updated plan
        self._post(f"/api/tasks/{tid}/approve", {})
        t3 = self._wait_status(tid, {"ready"})
        self.assertTrue(t3["worktree_path"])
        self.assertTrue(Path(t3["worktree_path"]).is_dir())
        exec_calls = [c for c in plan_backend.calls if not c["read_only"]]
        self.assertEqual(len(exec_calls), 1)
        self.assertIn("email receipts", exec_calls[0]["prompt"].lower())

    def test_question_why_helper_and_schema_forward_migration(self) -> None:
        """Clarifying questions persist optional `why` helper, and legacy DBs safely migrate plan_json & why."""
        import sqlite3

        # 1. Verify safe forward migration on a legacy DB missing plan_json and questions.why
        legacy_path = self.tmp / "legacy.db"
        conn = sqlite3.connect(str(legacy_path))
        conn.executescript(
            """
            CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE tasks (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
                prompt TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', plan_text TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE questions (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, prompt TEXT NOT NULL,
                options_json TEXT NOT NULL DEFAULT '[]', recommended TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '', answered_by TEXT NOT NULL DEFAULT '',
                answered_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
            """
        )
        conn.commit()
        conn.close()

        migrated_db = Database(legacy_path)
        try:
            tcols = {r["name"] for r in migrated_db.query_all("PRAGMA table_info(tasks)")}
            qcols = {r["name"] for r in migrated_db.query_all("PRAGMA table_info(questions)")}
            self.assertIn("plan_json", tcols)
            self.assertIn("why", qcols)
        finally:
            migrated_db.close()

        # 2. Verify clarifying question with `why` is persisted and exposed via bootstrap & task detail APIs
        repo = _init_repo(self.tmp / "q-why-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="q-why", verify_cmd="", ship_mode="manual")
        task = self.db.create_task(project_id=proj["id"], prompt="Set up notifications", mode="ship")
        self.db.add_questions(
            task["id"],
            [
                {
                    "question": "Who should receive alert emails?",
                    "options": ["Only admins", "Whole team"],
                    "recommended": "Only admins",
                    "why": "Keeps routine alerts focused without filling everyone's inbox.",
                }
            ],
            project_id=proj["id"],
        )
        boot = self._get("/api/bootstrap")
        matching = [q for q in boot["open_questions"] if q["task_id"] == task["id"]]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["why"], "Keeps routine alerts focused without filling everyone's inbox.")
        detail = self._get(f"/api/tasks/{task['id']}")
        self.assertEqual(detail["questions"][0]["why"], "Keeps routine alerts focused without filling everyone's inbox.")

    def test_quick_ask_readonly_streaming_followup_and_delete(self) -> None:
        """POST /api/ask runs read-only directly in project path, never creates tasks/worktrees, streams SSE, supports follow-ups & delete."""
        import queue
        import urllib.error

        repo = _init_repo(self.tmp / "ask-repo")
        (repo / "AGENTS.md").write_text("# Demo\nUse `demo-readonly stats` for live counts.\n")

        class AskFakeBackend(AgentBackend):
            id = "agy"
            label = "Ask Fake"

            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {
                    "id": "agy",
                    "label": "Ask Fake",
                    "installed": True,
                    "authenticated": True,
                    "version": "1.0",
                    "auth_detail": "ok",
                    "binary": "/usr/bin/true",
                    "models": [],
                }

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                model: str = "",
                effort: str = "",
                json_schema=None,
                read_only: bool = False,
                timeout_seconds: int = 1800,
                idle_timeout_seconds: int = 300,
                tool_idle_timeout_seconds: int = 720,
                on_event=None,
                cancel_event=None,
                proc_holder=None,
            ) -> TurnResult:
                self.calls.append(
                    {
                        "cwd": str(cwd),
                        "prompt": prompt,
                        "session_id": session_id,
                        "effort": effort,
                        "read_only": read_only,
                    }
                )
                sid = session_id or "ask-sess-42"
                if on_event:
                    on_event({"type": "init", "session_id": sid})
                    on_event(
                        {
                            "type": "tool",
                            "state": "DONE",
                            "name": "read_file",
                            "parameters": {"Path": "AGENTS.md"},
                            "output": "ok",
                            "duration_seconds": 0.05,
                        }
                    )
                if len(self.calls) == 1:
                    if on_event:
                        on_event({"type": "text_delta", "delta": "42 users signed up ", "state": "ACTIVE"})
                        on_event({"type": "text_delta", "delta": "this week.", "state": "ACTIVE"})
                    return TurnResult(
                        ok=True,
                        session_id=sid,
                        text="42 users signed up this week. (key leak guard: sk-ad72ca9106932a133eb11ec5b359321a)",
                    )
                if on_event:
                    on_event({"type": "text_delta", "delta": "18 were on Pro.", "state": "ACTIVE"})
                return TurnResult(ok=True, session_id=sid, text="18 of them upgraded to Pro.")

        ask_backend = AskFakeBackend()
        self.backends._map["agy"] = ask_backend
        proj = onboard_local_project(self.db, path=str(repo), name="jarbird-demo", verify_cmd="", ship_mode="manual")

        # Subscribe to SSE event bus to verify ask.delta, ask.tool, ask.done
        ev_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.db.subscribe(ev_q)
        try:
            created = self._post(
                "/api/ask",
                {"project_id": proj["id"], "question": "How many users signed up this week?"},
            )
            self.assertTrue(created["ok"])
            aid = created["ask"]["id"]

            # Wait for turn 1 to finish
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = self._get(f"/api/ask/{aid}")["ask"]
                if cur["status"] == "done":
                    break
                time.sleep(0.05)
            cur = self._get(f"/api/ask/{aid}")["ask"]
            self.assertEqual(cur["status"], "done")
            self.assertEqual(cur["session_id"], "ask-sess-42")
            self.assertEqual(len(cur["messages"]), 2)
            self.assertEqual(cur["messages"][0]["role"], "user")
            self.assertEqual(cur["messages"][1]["role"], "assistant")
            self.assertIn("42 users signed up this week.", cur["messages"][1]["content"])
            # Defense-in-depth secret redaction
            self.assertNotIn("sk-ad72ca9106932a133eb11ec5b359321a", cur["messages"][1]["content"])
            self.assertEqual(cur["messages"][1]["tools"][0]["name"], "read_file")

            # Verify read-only execution directly in project path, low effort by default, NO worktree, NO task row
            self.assertEqual(len(ask_backend.calls), 1)
            c1 = ask_backend.calls[0]
            self.assertEqual(Path(c1["cwd"]).resolve(), repo.resolve())
            self.assertTrue(c1["read_only"])
            self.assertEqual(c1["effort"], "low")
            self.assertIn("NEVER edit", c1["prompt"])
            self.assertEqual(list(self.runner.worktrees_root.iterdir()), [])
            self.assertEqual(self._get("/api/tasks")["tasks"], [])

            # Verify SSE events were emitted (including ask.status)
            seen_kinds: set[str] = set()
            while not ev_q.empty():
                ev = ev_q.get_nowait()
                if ev["payload"].get("thread_id") == aid:
                    seen_kinds.add(ev["kind"])
            self.assertTrue({"ask.status", "ask.delta", "ask.tool", "ask.done"}.issubset(seen_kinds))

            # Turn 2: multi-turn follow-up reusing session_id
            followed = self._post(
                "/api/ask",
                {"thread_id": aid, "question": "How many of those upgraded to Pro?"},
            )
            self.assertTrue(followed["ok"])

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur2 = self._get(f"/api/ask/{aid}")["ask"]
                if cur2["status"] == "done" and len(cur2["messages"]) == 4:
                    break
                time.sleep(0.05)
            cur2 = self._get(f"/api/ask/{aid}")["ask"]
            self.assertEqual(cur2["status"], "done")
            self.assertEqual(len(cur2["messages"]), 4)
            self.assertEqual(cur2["messages"][3]["content"], "18 of them upgraded to Pro.")

            self.assertEqual(len(ask_backend.calls), 2)
            self.assertEqual(ask_backend.calls[1]["session_id"], "ask-sess-42")
            self.assertTrue(ask_backend.calls[1]["read_only"])
            # Still zero tasks and zero worktrees
            self.assertEqual(self._get("/api/tasks")["tasks"], [])
            self.assertEqual(list(self.runner.worktrees_root.iterdir()), [])

            # List & Delete
            listed = self._get(f"/api/ask?project_id={proj['id']}")["asks"]
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["id"], aid)

            deleted = self._delete(f"/api/ask/{aid}")
            self.assertTrue(deleted["ok"])
            self.assertEqual(self._get(f"/api/ask?project_id={proj['id']}")["asks"], [])
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._get(f"/api/ask/{aid}")
            self.assertEqual(ctx.exception.code, 404)
        finally:
            self.db.unsubscribe(ev_q)

    def test_quick_ask_low_effort_default_and_live_progress_events(self) -> None:
        """Quick Ask defaults to low effort (unless explicitly overridden), deduplicates tool traces, and emits live phase progress SSE events."""
        import queue

        repo = _init_repo(self.tmp / "ask-progress-repo")
        (repo / "AGENTS.md").write_text("# Demo\nRead-only CLI: `jarbird-readonly stats`\n")

        class ProgressAskBackend(AgentBackend):
            id = "agy"
            label = "Progress Ask Fake"

            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {
                    "id": "agy",
                    "label": "Progress Ask Fake",
                    "installed": True,
                    "authenticated": True,
                    "version": "1.0",
                    "auth_detail": "ok",
                    "binary": "/usr/bin/true",
                    "models": [],
                }

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                model: str = "",
                effort: str = "",
                json_schema=None,
                read_only: bool = False,
                timeout_seconds: int = 1800,
                idle_timeout_seconds: int = 300,
                tool_idle_timeout_seconds: int = 720,
                on_event=None,
                cancel_event=None,
                proc_holder=None,
            ) -> TurnResult:
                self.calls.append({"effort": effort, "read_only": read_only, "prompt": prompt})
                sid = session_id or "ask-prog-1"
                if on_event:
                    on_event({"type": "init", "session_id": sid})
                    on_event(
                        {
                            "type": "tool",
                            "state": "ACTIVE",
                            "name": "read_file",
                            "parameters": {"Path": str(repo / "AGENTS.md"), "unused_blob": "x" * 500},
                            "output": "",
                        }
                    )
                    on_event(
                        {
                            "type": "tool",
                            "state": "DONE",
                            "name": "read_file",
                            "parameters": {"Path": str(repo / "AGENTS.md")},
                            "output": "ok",
                            "duration_seconds": 0.12,
                        }
                    )
                    on_event(
                        {
                            "type": "tool",
                            "state": "ACTIVE",
                            "name": "run_command",
                            "parameters": {"CommandLine": "jarbird-readonly stats --token sk-ad72ca9106932a133eb11ec5b359321a"},
                            "output": "",
                        }
                    )
                    on_event(
                        {
                            "type": "tool",
                            "state": "DONE",
                            "name": "run_command",
                            "parameters": {"CommandLine": "jarbird-readonly stats --token sk-ad72ca9106932a133eb11ec5b359321a"},
                            "output": "128 active users",
                            "duration_seconds": 0.25,
                        }
                    )
                    on_event({"type": "text_delta", "delta": "128 active users today.", "state": "ACTIVE"})
                return TurnResult(ok=True, session_id=sid, text="128 active users today.")

        prog_backend = ProgressAskBackend()
        self.backends._map["agy"] = prog_backend
        proj = onboard_local_project(self.db, path=str(repo), name="jarbird-live", verify_cmd="", ship_mode="manual")
        # Even when project & global default effort is "high", Quick Ask MUST default to "low"
        self.db.update_project(proj["id"], {"default_effort": "high"})
        self.db.set_setting("default_effort", "high")

        ev_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.db.subscribe(ev_q)
        try:
            created = self._post(
                "/api/ask",
                {"project_id": proj["id"], "question": "How many active users today?"},
            )
            aid = created["ask"]["id"]

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = self._get(f"/api/ask/{aid}")["ask"]
                if cur["status"] == "done":
                    break
                time.sleep(0.05)

            cur = self._get(f"/api/ask/{aid}")["ask"]
            self.assertEqual(cur["status"], "done")
            self.assertEqual(prog_backend.calls[0]["effort"], "low")
            self.assertIn("1–3 tool calls", prog_backend.calls[0]["prompt"])

            # Verify ACTIVE -> DONE pairs deduplicated cleanly to 2 persisted tools & duration recorded
            assistant_msg = cur["messages"][1]
            self.assertEqual(len(assistant_msg["tools"]), 2)
            self.assertEqual(assistant_msg["tools"][0]["name"], "read_file")
            self.assertEqual(assistant_msg["tools"][1]["name"], "run_command")
            self.assertGreaterEqual(assistant_msg.get("duration_seconds", 0.0), 0.0)
            self.assertNotIn("sk-ad72ca9106932a133eb11ec5b359321a", json.dumps(assistant_msg["tools"]))

            # Collect SSE lifecycle events for this thread
            thread_events: list[dict[str, Any]] = []
            while not ev_q.empty():
                ev = ev_q.get_nowait()
                if ev["payload"].get("thread_id") == aid:
                    thread_events.append(ev)

            status_events = [e for e in thread_events if e["kind"] == "ask.status"]
            phases = [e["payload"].get("phase") for e in status_events]
            self.assertEqual(phases, ["searching", "reading", "querying", "answering"])
            for se in status_events:
                self.assertTrue(se["payload"].get("started_at"), f"Missing started_at in {se}")

            tool_events = [e for e in thread_events if e["kind"] == "ask.tool"]
            self.assertEqual(len(tool_events), 4)
            # Clean parameters: secret redacted & irrelevant oversized keys stripped
            self.assertNotIn("unused_blob", tool_events[0]["payload"]["parameters"])
            self.assertNotIn("sk-ad72ca9106932a133eb11ec5b359321a", json.dumps(tool_events))
            self.assertEqual(tool_events[0]["payload"]["phase"], "reading")
            self.assertEqual(tool_events[2]["payload"]["phase"], "querying")

            done_events = [e for e in thread_events if e["kind"] == "ask.done"]
            self.assertEqual(len(done_events), 1)
            self.assertTrue(done_events[0]["payload"].get("started_at"))
            self.assertGreaterEqual(done_events[0]["payload"].get("duration_seconds", -1), 0.0)

            # Explicit higher effort override is honored when user requests it
            self._post(
                "/api/ask",
                {"thread_id": aid, "question": "Deep dive on retention cohorts", "effort": "high"},
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur2 = self._get(f"/api/ask/{aid}")["ask"]
                if cur2["status"] == "done" and len(cur2["messages"]) == 4:
                    break
                time.sleep(0.05)
            self.assertEqual(len(prog_backend.calls), 2)
            self.assertEqual(prog_backend.calls[1]["effort"], "high")
        finally:
            self.db.unsubscribe(ev_q)

    def test_voice_transcribe_wav_fast_path_ffmpeg_fallback_status_and_no_secret_leak(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import os
        import struct
        from workbench.server import transcribe as transcribe_mod

        def make_wav_bytes(num_samples: int = 160) -> bytes:
            pcm = b"\x00\x00" * num_samples
            header = struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF",
                36 + len(pcm),
                b"WAVE",
                b"fmt ",
                16,
                1,
                1,
                16000,
                32000,
                2,
                16,
                b"data",
                len(pcm),
            )
            return header + pcm

        wav_sample = make_wav_bytes()
        secret_token = "omlx-test-secret-do-not-leak-98765"
        captured_requests: list[dict[str, Any]] = []
        omlx_state: dict[str, Any] = {
            "health_code": 200,
            "health_body": {"status": "healthy"},
            "transcribe_code": 200,
            "transcribe_body": {"text": "  Build the settings page.  \n"},
        }

        class MockOmlxHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/health":
                    body = json.dumps(omlx_state["health_body"]).encode("utf-8")
                    self.send_response(omlx_state["health_code"])
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                ctype = self.headers.get("Content-Type") or ""
                audio_bytes, file_mime, fname, model, lang = transcribe_mod.parse_multipart_upload(ctype, raw)
                captured_requests.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization") or "",
                        "content_type": ctype,
                        "audio_bytes": audio_bytes,
                        "file_mime": file_mime,
                        "filename": fname,
                        "model": model,
                        "language": lang,
                    }
                )
                body = json.dumps(omlx_state["transcribe_body"]).encode("utf-8")
                self.send_response(omlx_state["transcribe_code"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        mock_omlx = ThreadingHTTPServer(("127.0.0.1", 0), MockOmlxHandler)
        mock_port = mock_omlx.server_address[1]
        t_srv = threading.Thread(target=mock_omlx.serve_forever, daemon=True)
        t_srv.start()
        self.addCleanup(mock_omlx.server_close)
        self.addCleanup(mock_omlx.shutdown)

        omlx_home = self.tmp / "omlx-home-empty"
        omlx_home.mkdir(parents=True, exist_ok=True)
        env_patch = {
            "SWARM_OMLX_URL": f"http://127.0.0.1:{mock_port}",
            "SWARM_STT_MODEL": "parakeet-v3",
            "SWARM_OMLX_API_KEY": secret_token,
            "SWARM_OMLX_HOME": str(omlx_home),
        }

        with mock.patch.dict(os.environ, env_patch, clear=False):
            # 1. GET /api/transcribe/status -> healthy
            st = self._get("/api/transcribe/status")
            self.assertTrue(st["available"])
            self.assertEqual(st["provider"], "omlx")
            self.assertEqual(st["model"], "parakeet-v3")
            self.assertEqual(st["state"], "ready")

            # 2. GET /api/transcribe/status -> loading (503) reports unavailable
            omlx_state["health_code"] = 503
            omlx_state["health_body"] = {"status": "loading"}
            st_loading = self._get("/api/transcribe/status")
            self.assertFalse(st_loading["available"])
            self.assertEqual(st_loading["provider"], "omlx")
            self.assertEqual(st_loading["model"], "parakeet-v3")
            self.assertEqual(st_loading["state"], "loading")
            omlx_state["health_code"] = 200
            omlx_state["health_body"] = {"status": "healthy"}

            # 3. Fast path: raw binary audio/wav skips ffmpeg completely and forwards multipart to oMLX
            with mock.patch.object(transcribe_mod, "transcode_to_wav", side_effect=AssertionError("ffmpeg should be skipped for WAV")):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{self.server.port}/api/transcribe?filename=dictation.wav",
                    data=wav_sample,
                    headers={"Content-Type": "audio/wav"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    res = json.loads(resp.read().decode("utf-8"))

            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "Build the settings page.")
            self.assertEqual(res["model"], "parakeet-v3")
            self.assertIsInstance(res["duration_ms"], int)
            self.assertGreaterEqual(res["duration_ms"], 0)
            self.assertNotIn(secret_token, json.dumps(res))

            self.assertEqual(len(captured_requests), 1)
            sent = captured_requests[0]
            self.assertEqual(sent["path"], "/v1/audio/transcriptions")
            self.assertEqual(sent["auth"], f"Bearer {secret_token}")
            self.assertIn("multipart/form-data", sent["content_type"])
            self.assertEqual(sent["model"], "parakeet-v3")
            self.assertEqual(sent["audio_bytes"], wav_sample)

            # 4. Non-WAV fallback: base64 WebM data URL invokes ffmpeg with 16kHz mono PCM WAV args
            ffmpeg_invocations: list[list[str]] = []

            def fake_ffmpeg(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                ffmpeg_invocations.append(cmd)
                out_path = Path(cmd[-1])
                out_path.write_bytes(wav_sample)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            webm_fake = b"\x1a\x45\xdf\xa3fake-webm-opus-payload"
            data_url = "data:audio/webm;codecs=opus;base64," + base64.b64encode(webm_fake).decode("ascii")
            with (
                mock.patch.object(transcribe_mod, "find_ffmpeg", return_value="/run/current-system/sw/bin/ffmpeg"),
                mock.patch.object(transcribe_mod.subprocess, "run", side_effect=fake_ffmpeg),
            ):
                res_webm = self._post(
                    "/api/transcribe",
                    {"audio_base64": data_url, "filename": "clip.webm"},
                )

            self.assertTrue(res_webm["ok"])
            self.assertEqual(res_webm["text"], "Build the settings page.")
            self.assertEqual(len(ffmpeg_invocations), 1)
            ff_cmd = ffmpeg_invocations[0]
            self.assertEqual(ff_cmd[0], "/run/current-system/sw/bin/ffmpeg")
            self.assertIn("16000", ff_cmd)
            self.assertIn("pcm_s16le", ff_cmd)
            self.assertEqual(captured_requests[-1]["audio_bytes"], wav_sample)

            # 5. Multipart direct upload with custom model override
            mp_body, mp_ctype = transcribe_mod.encode_multipart_form(
                fields=[("model", "custom-stt")],
                files=[("file", "note.wav", "audio/wav", wav_sample)],
            )
            mp_req = urllib.request.Request(
                f"http://127.0.0.1:{self.server.port}/api/transcribe",
                data=mp_body,
                headers={"Content-Type": mp_ctype},
                method="POST",
            )
            with urllib.request.urlopen(mp_req, timeout=10) as resp:
                mp_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(mp_res["ok"])
            self.assertEqual(mp_res["model"], "custom-stt")
            self.assertEqual(captured_requests[-1]["model"], "custom-stt")

            # 6. Upstream error never leaks the API key
            omlx_state["transcribe_code"] = 500
            omlx_state["transcribe_body"] = {"detail": f"Backend error for token {secret_token}"}
            err_req = urllib.request.Request(
                f"http://127.0.0.1:{self.server.port}/api/transcribe",
                data=wav_sample,
                headers={"Content-Type": "audio/wav"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(err_req, timeout=10)
            self.assertEqual(ctx.exception.code, 500)
            err_payload = ctx.exception.read().decode("utf-8")
            self.assertNotIn(secret_token, err_payload)
            self.assertIn("[REDACTED]", err_payload)

            # 7. Empty upload rejected cleanly with 400
            empty_req = urllib.request.Request(
                f"http://127.0.0.1:{self.server.port}/api/transcribe",
                data=b"",
                headers={"Content-Type": "audio/wav"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_empty:
                urllib.request.urlopen(empty_req, timeout=10)
            self.assertEqual(ctx_empty.exception.code, 400)

        # 8. Fallback key resolution from ~/.omlx/settings.json when env vars are unset
        settings_file = self.tmp / "omlx-settings.json"
        settings_file.write_text(json.dumps({"auth": {"api_key": "fallback-file-key"}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"SWARM_OMLX_API_KEY": "", "OMLX_API_KEY": ""}, clear=False):
            self.assertEqual(transcribe_mod.resolve_omlx_api_key(settings_file), "fallback-file-key")

        # 9. Unreachable oMLX URL reports available=False cleanly
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        with mock.patch.dict(
            os.environ,
            {"SWARM_OMLX_URL": f"http://127.0.0.1:{closed_port}", "SWARM_OMLX_HOME": str(omlx_home)},
            clear=False,
        ):
            st_down = self._get("/api/transcribe/status")
            self.assertFalse(st_down["available"])
            self.assertEqual(st_down["provider"], "omlx")
            self.assertEqual(st_down["model"], "parakeet-v3")
            self.assertEqual(st_down["state"], "unavailable")

    def test_voice_transcribe_auto_reloads_and_loads_model_when_not_loaded(self) -> None:
        """transcribe_audio automatically calls /admin/api/reload + /v1/models/{id}/load and retries on 'model is not loaded'."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import os
        import struct
        from workbench.server import transcribe as transcribe_mod

        pcm = b"\x00\x00" * 160
        wav_sample = (
            struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF",
                36 + len(pcm),
                b"WAVE",
                b"fmt ",
                16,
                1,
                1,
                16000,
                32000,
                2,
                16,
                b"data",
                len(pcm),
            )
            + pcm
        )

        secret_token = "omlx-autoload-secret-42"
        omlx_home = self.tmp / "omlx-autoload-home"
        (omlx_home / "models" / "parakeet-tdt-0.6b-v3").mkdir(parents=True, exist_ok=True)

        events: list[tuple[str, str]] = []
        state: dict[str, Any] = {
            "discovered": False,
            "loaded": False,
            "use_admin_load_fallback": False,
        }

        class AutoLoadOmlxHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _reply_json(self, code: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                events.append(("GET", self.path))
                if self.path == "/health":
                    self._reply_json(200, {"status": "healthy"})
                    return
                if self.path == "/v1/models/status":
                    if self.headers.get("Authorization") != f"Bearer {secret_token}":
                        self._reply_json(401, {"detail": "unauthorized"})
                        return
                    models = []
                    if state["discovered"]:
                        models.append(
                            {
                                "id": "parakeet-tdt-0.6b-v3",
                                "model_alias": "parakeet-v3",
                                "is_hidden": True,
                                "loaded": state["loaded"],
                                "is_loading": False,
                            }
                        )
                    self._reply_json(200, {"models": models})
                    return
                if self.path == "/v1/models":
                    self._reply_json(200, {"object": "list", "data": []})
                    return
                self._reply_json(404, {"detail": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length) if length > 0 else b""
                events.append(("POST", self.path))

                if self.headers.get("Authorization") != f"Bearer {secret_token}":
                    self._reply_json(401, {"detail": "unauthorized"})
                    return

                if self.path == "/admin/api/reload":
                    state["discovered"] = True
                    self._reply_json(200, {"status": "ok", "message": "reloaded"})
                    return

                if self.path == "/v1/models/parakeet-tdt-0.6b-v3/load":
                    if state["use_admin_load_fallback"]:
                        self._reply_json(404, {"detail": "use admin load"})
                        return
                    if not state["discovered"]:
                        self._reply_json(404, {"detail": "Model not found: parakeet-tdt-0.6b-v3"})
                        return
                    state["loaded"] = True
                    self._reply_json(200, {"status": "ok", "model_id": "parakeet-tdt-0.6b-v3"})
                    return

                if self.path == "/admin/api/models/parakeet-tdt-0.6b-v3/load":
                    if not state["discovered"]:
                        self._reply_json(404, {"detail": "Model not found: parakeet-tdt-0.6b-v3"})
                        return
                    state["loaded"] = True
                    self._reply_json(200, {"status": "ok", "model_id": "parakeet-tdt-0.6b-v3"})
                    return

                if self.path == "/v1/audio/transcriptions":
                    if not state["loaded"]:
                        self._reply_json(400, {"detail": "model is not loaded"})
                        return
                    self._reply_json(200, {"text": "Live dictation works automatically."})
                    return

                self._reply_json(404, {"detail": "not found"})

        mock_omlx = ThreadingHTTPServer(("127.0.0.1", 0), AutoLoadOmlxHandler)
        mock_port = mock_omlx.server_address[1]
        t_srv = threading.Thread(target=mock_omlx.serve_forever, daemon=True)
        t_srv.start()
        self.addCleanup(mock_omlx.server_close)
        self.addCleanup(mock_omlx.shutdown)

        env_patch = {
            "SWARM_OMLX_URL": f"http://127.0.0.1:{mock_port}",
            "SWARM_STT_MODEL": "parakeet-v3",
            "SWARM_OMLX_API_KEY": secret_token,
            "SWARM_OMLX_HOME": str(omlx_home),
        }

        with mock.patch.dict(os.environ, env_patch, clear=False):
            # 1. End-to-end via HTTP /api/transcribe: initial "model is not loaded" triggers reload + load + retry
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.server.port}/api/transcribe?filename=dictation.wav",
                data=wav_sample,
                headers={"Content-Type": "audio/wav"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                res = json.loads(resp.read().decode("utf-8"))

            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "Live dictation works automatically.")
            self.assertTrue(state["discovered"])
            self.assertTrue(state["loaded"])

            post_paths = [p for m, p in events if m == "POST"]
            self.assertIn("/admin/api/reload", post_paths)
            self.assertIn("/v1/models/parakeet-tdt-0.6b-v3/load", post_paths)
            self.assertEqual(post_paths.count("/v1/audio/transcriptions"), 2)
            self.assertLess(post_paths.index("/admin/api/reload"), post_paths.index("/v1/models/parakeet-tdt-0.6b-v3/load"))

            # 2. Verify /admin/api/models/{id}/load fallback works when /v1/models/{id}/load returns 404
            events.clear()
            state["loaded"] = False
            state["use_admin_load_fallback"] = True
            res2 = transcribe_mod.transcribe_audio(wav_sample, mime="audio/wav", filename="dictation.wav")
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["text"], "Live dictation works automatically.")
            post_paths_2 = [p for m, p in events if m == "POST"]
            self.assertIn("/v1/models/parakeet-tdt-0.6b-v3/load", post_paths_2)
            self.assertIn("/admin/api/models/parakeet-tdt-0.6b-v3/load", post_paths_2)

            # 3. Verify background warmup thread loads model asynchronously on server startup
            events.clear()
            state["discovered"] = False
            state["loaded"] = False
            state["use_admin_load_fallback"] = False
            warm_app = WorkbenchApp(
                db=self.db,
                backends=self.backends,
                runner=self.runner,
                static_dir=self.static_dir,
                data_dir=self.data_dir,
                warmup_stt=True,
            )
            t_warm = warm_app.start_stt_warmup()
            self.assertIsNotNone(t_warm)
            assert t_warm is not None
            t_warm.join(timeout=5.0)
            self.assertTrue(state["discovered"])
            self.assertTrue(state["loaded"])

    def test_voice_transcribe_status_downloading_and_ready(self) -> None:
        """/api/transcribe/status reports 'downloading' when only downloads folder exists and 'ready' when loaded."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import os
        import struct
        from workbench.server import transcribe as transcribe_mod

        omlx_home = self.tmp / "omlx-status-home"
        downloads_model_dir = omlx_home / "downloads" / "parakeet-tdt-0.6b-v3"
        models_model_dir = omlx_home / "models" / "parakeet-tdt-0.6b-v3"
        downloads_model_dir.mkdir(parents=True, exist_ok=True)

        omlx_state: dict[str, Any] = {"models": []}

        class StatusOmlxHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _reply_json(self, code: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._reply_json(200, {"status": "healthy"})
                    return
                if self.path == "/v1/models/status":
                    self._reply_json(200, {"models": omlx_state["models"]})
                    return
                if self.path == "/v1/models":
                    self._reply_json(200, {"object": "list", "data": []})
                    return
                self._reply_json(404, {"detail": "not found"})

        mock_omlx = ThreadingHTTPServer(("127.0.0.1", 0), StatusOmlxHandler)
        mock_port = mock_omlx.server_address[1]
        t_srv = threading.Thread(target=mock_omlx.serve_forever, daemon=True)
        t_srv.start()
        self.addCleanup(mock_omlx.server_close)
        self.addCleanup(mock_omlx.shutdown)

        env_patch = {
            "SWARM_OMLX_URL": f"http://127.0.0.1:{mock_port}",
            "SWARM_STT_MODEL": "parakeet-v3",
            "SWARM_OMLX_API_KEY": "status-test-key",
            "SWARM_OMLX_HOME": str(omlx_home),
        }

        pcm = b"\x00\x00" * 160
        wav_sample = (
            struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF",
                36 + len(pcm),
                b"WAVE",
                b"fmt ",
                16,
                1,
                1,
                16000,
                32000,
                2,
                16,
                b"data",
                len(pcm),
            )
            + pcm
        )

        with mock.patch.dict(os.environ, env_patch, clear=False):
            # 1. Only ~/.omlx/downloads/parakeet-tdt-0.6b-v3 exists -> downloading state + friendly message
            st_dl = self._get("/api/transcribe/status")
            self.assertFalse(st_dl["available"])
            self.assertEqual(st_dl["state"], "downloading")
            self.assertFalse(st_dl["loaded"])
            self.assertEqual(st_dl["message"], transcribe_mod.DOWNLOADING_MESSAGE)

            # POST /api/transcribe while downloading returns friendly 503 instead of raw oMLX error
            dl_req = urllib.request.Request(
                f"http://127.0.0.1:{self.server.port}/api/transcribe",
                data=wav_sample,
                headers={"Content-Type": "audio/wav"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_dl:
                urllib.request.urlopen(dl_req, timeout=10)
            self.assertEqual(ctx_dl.exception.code, 503)
            dl_err = json.loads(ctx_dl.exception.read().decode("utf-8"))
            self.assertEqual(dl_err["error"], transcribe_mod.DOWNLOADING_MESSAGE)

            # 2. Download completes (moved into models/) and oMLX reports loaded=False -> available standby
            models_model_dir.parent.mkdir(parents=True, exist_ok=True)
            downloads_model_dir.rename(models_model_dir)
            omlx_state["models"] = [
                {
                    "id": "parakeet-tdt-0.6b-v3",
                    "model_alias": "parakeet-v3",
                    "is_hidden": True,
                    "loaded": False,
                    "is_loading": False,
                }
            ]
            st_standby = self._get("/api/transcribe/status")
            self.assertTrue(st_standby["available"])
            self.assertEqual(st_standby["state"], "standby")
            self.assertFalse(st_standby["loaded"])
            self.assertEqual(st_standby["resolved_model"], "parakeet-tdt-0.6b-v3")

            # 3. Model loaded in oMLX -> ready
            omlx_state["models"][0]["loaded"] = True
            st_ready = self._get("/api/transcribe/status")
            self.assertTrue(st_ready["available"])
            self.assertEqual(st_ready["state"], "ready")
            self.assertTrue(st_ready["loaded"])
            self.assertEqual(st_ready["resolved_model"], "parakeet-tdt-0.6b-v3")

    def test_voice_dictation_input_feedback_bundle_and_behavior(self) -> None:
        """Built frontend exposes active voice transcription state in input boxes and passes JS dictation tests."""
        import re
        import shutil

        with urllib.request.urlopen(self.base + "/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")

        m = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', html)
        self.assertIsNotNone(m, "Built index.html must reference a compiled JS asset")
        assert m is not None
        with urllib.request.urlopen(self.base + m.group(1), timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            js_bundle = resp.read().decode("utf-8")

        # Compiled UI bundle exposes active dictation state & locked input without redundant inline banners
        for marker in (
            "data-dictation-phase",
            "data-dictation-locked",
        ):
            self.assertIn(marker, js_bundle, f"Expected compiled bundle to contain {marker!r}")

        for removed in (
            "data-dictation-banner",
            "Transcribing live",
            "Editable while speaking",
        ):
            self.assertNotIn(removed, js_bundle, f"Expected redundant banner text {removed!r} to be removed")

        # Run real TypeScript dictation state & concurrent-editing behavioral tests when Node >= 22 is available
        node_bin = shutil.which("node")
        if node_bin:
            ver = subprocess.run([node_bin, "-p", "process.versions.node.split('.')[0]"], capture_output=True, text=True)
            if ver.returncode == 0 and int(ver.stdout.strip() or "0") >= 22:
                web_dir = self.static_dir.parent
                res = subprocess.run(
                    [node_bin, "--test", "tests/voiceCapture.test.mjs"],
                    cwd=str(web_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"voiceCapture.test.mjs failed:\n{res.stdout}\n{res.stderr}")

    def test_voice_transcribe_long_wav_chunks_at_low_energy_and_dedupes_overlap(self) -> None:
        """Long (>22s) PCM WAV recordings are split at low-energy pauses and merged without dropping or doubling words."""
        import array
        import io
        import math
        import os
        import wave
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from workbench.server import transcribe as transcribe_mod

        def _make_pcm_segment(seconds: float, amplitude: int, sample_rate: int = 16000) -> array.array:
            n = int(round(seconds * sample_rate))
            if amplitude == 0:
                return array.array("h", [0] * n)
            return array.array(
                "h",
                (int(amplitude * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)) for i in range(n)),
            )

        def _encode_wav(samples: array.array, sample_rate: int = 16000) -> bytes:
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(samples.tobytes())
            return buf.getvalue()

        # 1. Short WAV (<= 22s) stays a single untouched chunk.
        short_wav = _encode_wav(_make_pcm_segment(5.0, 4000))
        self.assertEqual(transcribe_mod.split_long_wav_chunks(short_wav), [short_wav])

        # 2. 55-second WAV with clear low-energy pauses at ~20.0s and ~40.0s.
        long_samples = array.array("h")
        long_samples.extend(_make_pcm_segment(19.8, 5000))
        long_samples.extend(_make_pcm_segment(0.4, 0))  # quiet trough around 20.0s
        long_samples.extend(_make_pcm_segment(19.6, 5000))
        long_samples.extend(_make_pcm_segment(0.4, 0))  # quiet trough around 40.0s
        long_samples.extend(_make_pcm_segment(14.8, 5000))
        long_wav = _encode_wav(long_samples)

        chunks = transcribe_mod.split_long_wav_chunks(long_wav)
        self.assertEqual(len(chunks), 3)
        for chunk in chunks:
            with wave.open(io.BytesIO(chunk), "rb") as wf:
                dur = wf.getnframes() / float(wf.getframerate())
                self.assertLessEqual(dur, 22.05)
                self.assertGreater(dur, 5.0)

        # 3. End-to-end POST /api/transcribe merges overlapping boundary words across all 3 chunks.
        received_durations: list[float] = []
        chunk_replies = [
            "At the start of this long recording we explain the dropped text issue",
            "dropped text issue and then walk through the second part of the memo",
            "part of the memo before finishing cleanly when clicking stop.",
        ]

        class _ChunkFakeOMLX(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                ctype = self.headers.get("Content-Type") or ""
                audio_bytes, _mime, _fname, _model, _lang = transcribe_mod.parse_multipart_upload(ctype, raw)
                with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                    received_durations.append(wf.getnframes() / float(wf.getframerate()))
                idx = len(received_durations) - 1
                reply_text = chunk_replies[idx] if idx < len(chunk_replies) else ""
                body = json.dumps({"text": reply_text}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        fake_omlx = HTTPServer(("127.0.0.1", 0), _ChunkFakeOMLX)
        fake_port = fake_omlx.server_address[1]
        t = threading.Thread(target=fake_omlx.serve_forever, daemon=True)
        t.start()
        try:
            omlx_home = Path(self.tmp.name) / "omlx-long-chunk-home"
            (omlx_home / "models" / "parakeet-tdt-0.6b-v3").mkdir(parents=True, exist_ok=True)
            env_patch = {
                "SWARM_OMLX_URL": f"http://127.0.0.1:{fake_port}",
                "SWARM_OMLX_API_KEY": "test-key",
                "SWARM_STT_MODEL": "parakeet-v3",
                "SWARM_OMLX_HOME": str(omlx_home),
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{self.server.port}/api/transcribe?filename=long.wav",
                    data=long_wav,
                    headers={"Content-Type": "audio/wav"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    self.assertEqual(resp.status, 200)
                    res = json.loads(resp.read().decode("utf-8"))
        finally:
            fake_omlx.shutdown()
            fake_omlx.server_close()

        self.assertTrue(res["ok"])
        self.assertEqual(res["chunks"], 3)
        self.assertEqual(len(received_durations), 3)
        self.assertEqual(
            res["text"],
            "At the start of this long recording we explain the dropped text issue "
            "and then walk through the second part of the memo "
            "before finishing cleanly when clicking stop.",
        )

    def test_quick_ask_to_sprint_handoff_bundle_and_behavior(self) -> None:
        """Built frontend uses inline Quick Ask -> /to-sprint bar (no composer dump) and passes JS unit tests."""
        import re
        import shutil

        with urllib.request.urlopen(self.base + "/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")

        m = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', html)
        self.assertIsNotNone(m, "Built index.html must reference a compiled JS asset")
        assert m is not None
        with urllib.request.urlopen(self.base + m.group(1), timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            js_bundle = resp.read().decode("utf-8")

        for marker in (
            "/to-sprint",
            "data-quick-ask-sprint-bar",
            "data-quick-ask-start-sprint",
            "Full Q&A context attached",
            "Add extra direction (optional) — or press Enter to start sprint",
            "Start sprint",
        ):
            self.assertIn(marker, js_bundle, f"Expected compiled bundle to contain {marker!r}")

        for removed_marker in (
            "data-sprint-handoff-banner",
            "Sprint draft from Quick Ask",
            "Context from Quick Ask:",
        ):
            self.assertNotIn(
                removed_marker,
                js_bundle,
                f"Expected legacy composer-dump marker {removed_marker!r} to be removed from bundle",
            )

        node_bin = shutil.which("node")
        if node_bin:
            ver = subprocess.run([node_bin, "-p", "process.versions.node.split('.')[0]"], capture_output=True, text=True)
            if ver.returncode == 0 and int(ver.stdout.strip() or "0") >= 22:
                web_dir = self.static_dir.parent
                res = subprocess.run(
                    [node_bin, "--test", "tests/voiceCapture.test.mjs"],
                    cwd=str(web_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"voiceCapture.test.mjs failed:\n{res.stdout}\n{res.stderr}")

    def test_spa_deep_link_fallback_and_missing_asset_404(self) -> None:
        """SPA deep-link routes serve index.html with 200 while missing /assets/* and /api/* return 404."""
        index_html = (self.static_dir / "index.html").read_bytes()

        for route in (
            "/",
            "/needs-you",
            "/insights",
            "/settings",
            "/projects/proj_demo",
            "/tasks/task_demo",
            "/tasks/task_demo?project=proj_demo",
        ):
            with urllib.request.urlopen(self.base + route, timeout=5) as resp:
                self.assertEqual(resp.status, 200, f"Expected 200 for {route}")
                self.assertIn("text/html", resp.headers.get("Content-Type", ""))
                self.assertEqual(resp.read(), index_html, f"Expected index.html body for {route}")

        # Existing built asset is served with 200 and immutable caching
        built_assets = sorted((self.static_dir / "assets").glob("*.js"))
        self.assertTrue(built_assets, "Expected built JS asset in workbench/web/dist/assets")
        asset_name = built_assets[0].name
        with urllib.request.urlopen(self.base + f"/assets/{asset_name}", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("immutable", resp.headers.get("Cache-Control", ""))

        # Missing asset returns 404 instead of falling back to index.html
        with self.assertRaises(urllib.error.HTTPError) as ctx_asset:
            urllib.request.urlopen(self.base + "/assets/does-not-exist.js", timeout=5)
        self.assertEqual(ctx_asset.exception.code, 404)

        # Unknown /api/* route returns 404 JSON instead of falling back to index.html
        with self.assertRaises(urllib.error.HTTPError) as ctx_api:
            urllib.request.urlopen(self.base + "/api/does-not-exist", timeout=5)
        self.assertEqual(ctx_api.exception.code, 404)

    def test_detect_project_info_conventions(self) -> None:
        """Convention-based onboarding auto-detects branch promotion and command activation defaults."""
        # 1. Both dev and main branches -> release_branch = "main"
        repo_bm = _init_repo(self.tmp / "conv-branch")
        subprocess.run(["git", "-C", str(repo_bm), "checkout", "-b", "dev"], check=True, capture_output=True)
        info_bm = detect_project_info(repo_bm)
        self.assertEqual(info_bm["release_branch"], "main")
        self.assertEqual(info_bm["deploy_cmd"], "")

        # 2. flake.nix + justfile with parameterized switch target -> deploy_cmd = "just switch"
        repo_nix = _init_repo(self.tmp / "conv-nix")
        (repo_nix / "flake.nix").write_text("{ outputs = _: {}; }\n")
        (repo_nix / "justfile").write_text("default: switch\nswitch target_host=hostname:\n  echo ok\n")
        info_nix = detect_project_info(repo_nix)
        self.assertEqual(info_nix["release_branch"], "")
        self.assertEqual(info_nix["deploy_cmd"], "just switch")

        # 3. justfile with release: -> "just release"; deploy: -> "just deploy"
        repo_rel = _init_repo(self.tmp / "conv-release")
        (repo_rel / "justfile").write_text("release:\n  echo rel\n")
        self.assertEqual(detect_project_info(repo_rel)["deploy_cmd"], "just release")

        repo_dep = _init_repo(self.tmp / "conv-deploy")
        (repo_dep / "justfile").write_text("deploy env='prod':\n  echo dep\n")
        self.assertEqual(detect_project_info(repo_dep)["deploy_cmd"], "just deploy")

        # 4. fly.toml -> "fly deploy"
        repo_fly = _init_repo(self.tmp / "conv-fly")
        (repo_fly / "fly.toml").write_text("app = 'demo'\n")
        self.assertEqual(detect_project_info(repo_fly)["deploy_cmd"], "fly deploy")

    def test_command_auto_release_batches_detached_and_reconciles(self) -> None:
        """Command-based auto release batches updates, skips inline ship deploy, runs detached, and reconciles cleanly."""
        repo = _init_repo(self.tmp / "cmd-rel-repo")
        marker = self.tmp / "cmd-deploy-runs.log"
        deploy_cmd = f"git rev-parse HEAD >> {marker}"

        proj = onboard_local_project(self.db, path=str(repo), name="cmd-rel", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            proj["id"],
            {"deploy_cmd": deploy_cmd, "release_mode": "auto", "release_last_commit": ""},
        )
        self.runner._release_debounce_seconds = 0.0

        # 1. Untouched repo initializes release_last_commit to HEAD without triggering a surprise deploy
        self.runner.poll_releases_once()
        p0 = self.db.get_project(proj["id"])
        assert p0 is not None
        base_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(p0["release_last_commit"], base_head)
        self.assertEqual(p0["release_pending_count"], 0)
        self.assertFalse(marker.exists())

        # 2. Ship a real task via auto_merge while another task on the same project is active:
        #    ship_task_sync MUST NOT run deploy_cmd inline when release_mode == "auto"
        blocker = self.db.create_task(project_id=proj["id"], prompt="In-flight sibling", title="Sibling")
        self.db.update_task(blocker["id"], {"status": "running"})

        tid = self._post(
            "/api/tasks",
            {"project_id": proj["id"], "prompt": "Add greeting update 1", "skip_clarify": True},
        )["task"]["id"]
        self._wait_status(tid, {"shipped"}, timeout=10.0)
        self.assertFalse(marker.exists(), "deploy_cmd must not execute inline during ship_task_sync when release_mode is auto")

        # While blocker is still active, poll_releases_once enters batching (does not deploy yet)
        self.runner.poll_releases_once()
        p_batch = self.db.get_project(proj["id"])
        assert p_batch is not None
        self.assertEqual(p_batch["release_status"], "batching")
        self.assertEqual(p_batch["release_pending_count"], 1)
        self.assertFalse(marker.exists())

        # Add a second commit before blocker finishes so both updates batch into a single release
        (repo / "second.txt").write_text("v2\n")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Second update", "--no-gpg-sign"], check=True, capture_output=True)
        latest_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

        # Drain active task -> poll_releases_once launches detached deploy_cmd once for both commits
        self.db.update_task(blocker["id"], {"status": "shipped"})
        self.runner.poll_releases_once()

        res_file = self.runner.data_dir / "release-results" / f"{proj['id']}.json"
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if res_file.is_file():
                break
            p_chk = self.db.get_project(proj["id"])
            if p_chk and p_chk["release_status"] == "released":
                break
            time.sleep(0.1)

        # Reconcile result JSON -> released, release_last_commit updated, pending count = 0
        self.runner.poll_releases_once()
        p_done = self.db.get_project(proj["id"])
        assert p_done is not None
        self.assertEqual(p_done["release_status"], "released")
        self.assertEqual(p_done["release_last_commit"], latest_head)
        self.assertEqual(p_done["release_pending_count"], 0)
        self.assertTrue(p_done["release_last_at"])
        self.assertEqual(p_done["release_error"], "")
        self.assertFalse(res_file.exists())

        # Deploy command ran exactly once for the batched commits
        runs = marker.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(runs, [latest_head])

    def test_self_restarting_command_release_waits_for_fleet_wide_drain(self) -> None:
        """Self-restarting projects wait while ANY other project has an active task (fleet-wide drain)."""
        # Project A: self-restarting (contains workbench/server/runner.py + deploy_cmd with 'switch')
        repo_a = _init_repo(self.tmp / "fleet-self-repo")
        (repo_a / "workbench" / "server").mkdir(parents=True)
        (repo_a / "workbench" / "server" / "runner.py").write_text("# runner\n")
        subprocess.run(["git", "-C", str(repo_a), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo_a), "commit", "-m", "Add runner", "--no-gpg-sign"], check=True, capture_output=True)
        base_a = subprocess.run(["git", "-C", str(repo_a), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

        (repo_a / "config.nix").write_text("{}\n")
        subprocess.run(["git", "-C", str(repo_a), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo_a), "commit", "-m", "Update config", "--no-gpg-sign"], check=True, capture_output=True)
        head_a = subprocess.run(["git", "-C", str(repo_a), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

        marker = self.tmp / "fleet-switch.done"
        proj_a = onboard_local_project(self.db, path=str(repo_a), name="nix-config-sim", verify_cmd="", ship_mode="manual")
        self.db.update_project(
            proj_a["id"],
            {
                "deploy_cmd": f"echo switch > {marker}",
                "release_mode": "auto",
                "release_last_commit": base_a,
            },
        )

        # Project B: completely separate repo with 1 active task
        repo_b = _init_repo(self.tmp / "fleet-other-repo")
        proj_b = onboard_local_project(self.db, path=str(repo_b), name="other-app", verify_cmd="", ship_mode="manual")
        other_task = self.db.create_task(project_id=proj_b["id"], prompt="Working on other repo", title="Other Sprint")
        self.db.update_task(other_task["id"], {"status": "running"})

        self.runner._release_debounce_seconds = 0.0

        # Project A has 0 active tasks itself, yet MUST wait because Project B has an active task!
        self.runner.poll_releases_once()
        pa = self.db.get_project(proj_a["id"])
        assert pa is not None
        self.assertEqual(pa["release_status"], "batching")
        self.assertEqual(pa["release_pending_count"], 1)
        self.assertFalse(marker.exists())

        # Once Project B's task completes (fleet total_active == 0), Project A releases cleanly!
        self.db.update_task(other_task["id"], {"status": "shipped"})
        self.runner.poll_releases_once()

        res_file = self.runner.data_dir / "release-results" / f"{proj_a['id']}.json"
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if res_file.is_file():
                break
            p_chk = self.db.get_project(proj_a["id"])
            if p_chk and p_chk["release_status"] == "released":
                break
            time.sleep(0.1)

        self.runner.poll_releases_once()
        pa_done = self.db.get_project(proj_a["id"])
        assert pa_done is not None
        self.assertEqual(pa_done["release_status"], "released")
        self.assertEqual(pa_done["release_last_commit"], head_a)
        self.assertEqual(pa_done["release_pending_count"], 0)
        self.assertTrue(marker.is_file())

    def test_failed_command_release_auto_heals_with_swarm_release_sprint(self) -> None:
        """Failed command release in auto mode enters healing and spawns a swarm-release fix sprint with error tail."""
        repo = _init_repo(self.tmp / "cmd-heal-repo")
        base_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        (repo / "broken.nix").write_text("bad\n")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Introduce broken config", "--no-gpg-sign"], check=True, capture_output=True)

        proj = onboard_local_project(self.db, path=str(repo), name="cmd-heal", verify_cmd="", ship_mode="manual")
        self.db.update_project(
            proj["id"],
            {
                "deploy_cmd": "echo 'FATAL: nix eval missing attr foo' >&2; exit 2",
                "release_mode": "auto",
                "release_last_commit": base_sha,
            },
        )
        self.runner._release_debounce_seconds = 0.0

        # Launch detached release -> fails and writes result JSON with ok=False + error tail
        res = self.runner.trigger_release_sync(proj["id"])
        self.assertTrue(res.get("ok"))
        self.assertTrue(res.get("releasing"))

        res_file = self.runner.data_dir / "release-results" / f"{proj['id']}.json"
        deadline = time.time() + 10.0
        while time.time() < deadline and not res_file.is_file():
            time.sleep(0.1)
        self.assertTrue(res_file.is_file(), "Detached release should write result JSON on failure")

        # Reconcile failure in auto mode -> enters healing & spawns swarm-release fix task with failure log tail
        with mock.patch.object(self.runner, "enqueue") as mock_enq:
            self.runner.poll_releases_once()
            p_heal = self.db.get_project(proj["id"])
            assert p_heal is not None
            self.assertEqual(p_heal["release_status"], "healing")
            self.assertEqual(mock_enq.call_count, 1)

        fix_tasks = [t for t in self.db.list_tasks(project_id=proj["id"]) if t.get("created_by") == "swarm-release"]
        self.assertEqual(len(fix_tasks), 1)
        self.assertIn("FATAL: nix eval missing attr foo", fix_tasks[0]["prompt"])
        self.assertFalse(res_file.exists())

        # Stuck releasing timeout guard (> 20m past release_started_at without result file -> needs_attention, even if updated_at is fresh!)
        self.db.update_project(
            proj["id"],
            {"release_status": "releasing", "release_error": "", "release_started_at": "2020-01-01T00:00:00.000000Z"},
        )
        self.runner.reconcile_command_releases()
        p_stuck = self.db.get_project(proj["id"])
        assert p_stuck is not None
        self.assertEqual(p_stuck["release_status"], "needs_attention")
        self.assertIn("timed out", p_stuck["release_error"])

    def test_graceful_shutdown_preserves_active_task_and_terminates_child_process(self) -> None:
        """shutdown() sets _shutting_down, SIGTERMs child processes cleanly, leaves task state intact, and never logs user stop."""
        import sys

        repo = _init_repo(self.tmp / "graceful-shutdown-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="graceful-demo", verify_cmd="", ship_mode="manual")

        started_ev = threading.Event()
        spawned: dict[str, subprocess.Popen[str]] = {}

        class BlockingSubprocessBackend(AgentBackend):
            id = "agy"
            label = "Blocking Subprocess Fake"

            def binary(self) -> str | None:
                return sys.executable

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                model: str = "",
                effort: str = "",
                json_schema=None,
                read_only: bool = False,
                timeout_seconds: int = 1800,
                on_event=None,
                cancel_event=None,
                proc_holder=None,
            ) -> TurnResult:
                sid = session_id or "conv-graceful-42"
                if on_event:
                    on_event({"type": "init", "session_id": sid})
                proc = subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    cwd=str(cwd),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                spawned["proc"] = proc
                if proc_holder is not None:
                    proc_holder["proc"] = proc
                started_ev.set()
                try:
                    proc.wait(timeout=10)
                finally:
                    if proc_holder is not None:
                        proc_holder.pop("proc", None)
                    for pipe in (proc.stdout, proc.stderr):
                        if pipe:
                            pipe.close()
                return TurnResult(ok=False, session_id=sid, error="Stopped by user", exit_code=-15)

        self.backends._map["agy"] = BlockingSubprocessBackend()

        created = self._post(
            "/api/tasks",
            {"project_id": proj["id"], "prompt": "Long running task", "skip_clarify": True},
        )
        tid = created["task"]["id"]
        self.assertTrue(started_ev.wait(timeout=5.0), "Child process should have started")
        # Wait until DB records the session_id emitted by init
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = self.db.get_task(tid)
            if cur and cur["status"] == "running" and cur["session_id"] == "conv-graceful-42":
                break
            time.sleep(0.05)

        self.runner.shutdown()

        self.assertTrue(self.runner._shutting_down.is_set())
        self.assertIsNotNone(spawned["proc"].poll(), "Child process should have exited cleanly on SIGTERM")

        after = self.db.get_task(tid)
        assert after is not None
        self.assertEqual(after["status"], "running")
        self.assertEqual(after["session_id"], "conv-graceful-42")
        self.assertTrue(after["worktree_path"] and Path(after["worktree_path"]).is_dir())
        self.assertEqual(after["error"], "")
        self.assertEqual(after["finished_at"], "")

        msgs = self.db.list_messages(tid)
        sys_texts = [m["content"] for m in msgs if m["role"] == "system"]
        self.assertTrue(any("Paused cleanly for system update" in s for s in sys_texts), f"Expected pause checkpoint in {sys_texts}")
        self.assertFalse(any("Task stopped by user." in s for s in sys_texts), f"Must not log user stop: {sys_texts}")
        self.assertFalse(any("Execution failed" in s for s in sys_texts), f"Must not log execution failure: {sys_texts}")

    def test_resume_interrupted_recovers_running_session_shipping_rebase_and_swarm_parent(self) -> None:
        """resume_interrupted() continues running tasks with session_id, aborts half-finished shipping rebases and ships them, and rolls up swarming parents."""
        import os
        from workbench.server.git_ops import _git_dir, ensure_worktree, is_rebase_in_progress

        repo = _init_repo(self.tmp / "resume-full-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="resume-demo", verify_cmd="", ship_mode="auto_merge")

        # 1. Running task with existing session_id and isolated worktree
        t_run = self.db.create_task(project_id=proj["id"], title="Resume running task", prompt="Build widget")
        wt_run, br_run, base_run = ensure_worktree(
            repo=repo,
            worktrees_root=self.data_dir / "worktrees",
            project_id=proj["id"],
            task_id=t_run["id"],
            title=t_run["title"],
            default_branch="main",
        )
        (wt_run / "wip.txt").write_text("partial progress\n")
        self.db.update_task(
            t_run["id"],
            {
                "status": "running",
                "session_id": "conv-resume-99",
                "worktree_path": str(wt_run),
                "branch": br_run,
                "base_commit": base_run,
            },
        )

        # 2. Swarming parent with Child 1 already shipped and Child 2 stuck in 'shipping' mid-rebase + stale index.lock
        parent = self.db.create_task(project_id=proj["id"], title="Swarm parent mission", prompt="Big feature", mode="swarm")
        self.db.update_task(parent["id"], {"status": "swarming", "diff_summary": "1/2 workers done"})

        child_done = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="Done child",
            prompt="Part 1",
        )
        self.db.update_task(child_done["id"], {"status": "shipped"})

        t_ship = self.db.create_task(
            project_id=proj["id"],
            parent_task_id=parent["id"],
            title="Interrupted shipping child",
            prompt="Part 2",
        )
        wt_ship, br_ship, base_ship = ensure_worktree(
            repo=repo,
            worktrees_root=self.data_dir / "worktrees",
            project_id=proj["id"],
            task_id=t_ship["id"],
            title=t_ship["title"],
            default_branch="main",
        )
        (wt_ship / "shipped_feature.txt").write_text("recovered ship content\n")
        subprocess.run(["git", "-C", str(wt_ship), "add", "shipped_feature.txt"], check=True)
        subprocess.run(["git", "-C", str(wt_ship), "commit", "-m", "Add shipped_feature", "--no-gpg-sign"], check=True, capture_output=True)
        ship_head = subprocess.run(["git", "-C", str(wt_ship), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        # Advance main with a non-conflicting commit so rebase onto main pauses cleanly in rebase-merge
        (repo / "other_main.txt").write_text("main moved forward\n")
        subprocess.run(["git", "-C", str(repo), "add", "other_main.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Main moved", "--no-gpg-sign"], check=True, capture_output=True)

        # Put wt_ship into a genuine half-finished rebase state + drop a stale index.lock in its git dir
        rb_env = dict(os.environ)
        rb_env["GIT_SEQUENCE_EDITOR"] = "python3 -c \"import sys, pathlib; p = pathlib.Path(sys.argv[1]); p.write_text(p.read_text().replace('pick ', 'edit ', 1))\""
        rb_proc = subprocess.run(
            ["git", "-C", str(wt_ship), "rebase", "-i", "main"],
            env=rb_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(rb_proc.returncode, 0, f"Expected paused interactive rebase: {rb_proc.stderr}")
        self.assertTrue(is_rebase_in_progress(wt_ship), "Worktree should have an active rebase-merge state")
        gdir_ship = _git_dir(wt_ship)
        assert gdir_ship is not None
        stale_lock = gdir_ship / "index.lock"
        stale_lock.write_text("stale lock")
        self.assertTrue(stale_lock.is_file())

        self.db.update_task(
            t_ship["id"],
            {
                "status": "shipping",
                "worktree_path": str(wt_ship),
                "branch": br_ship,
                "base_commit": base_ship,
                "head_commit": ship_head,
            },
        )

        # 3. Triaging task interrupted before execution
        t_tri = self.db.create_task(project_id=proj["id"], title="Interrupted triage", prompt="Add triage greeting")
        self.db.update_task(t_tri["id"], {"status": "triaging"})

        # Simulate daemon restart with a fresh TaskRunner sharing the same SQLite DB
        fresh_runner = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        try:
            resumed = fresh_runner.resume_interrupted()
            self.assertIn(t_run["id"], resumed)
            self.assertIn(t_ship["id"], resumed)
            self.assertIn(t_tri["id"], resumed)

            # Verify shipping task aborted rebase, cleared stale lock, and completed ship_task_sync -> shipped!
            shipped_task = self._wait_status(t_ship["id"], {"shipped"}, timeout=10.0)
            self.assertEqual(shipped_task["status"], "shipped")
            self.assertEqual(shipped_task["error"], "")
            self.assertTrue((repo / "shipped_feature.txt").is_file())
            self.assertEqual((repo / "shipped_feature.txt").read_text(), "recovered ship content\n")
            self.assertFalse(stale_lock.exists())

            # Verify swarming parent mission automatically rolled up to shipped!
            parent_done = self._wait_status(parent["id"], {"shipped"}, timeout=10.0)
            self.assertEqual(parent_done["diff_summary"], "2/2 workers done")

            # Verify running task resumed with existing session_id + crisp continuation prompt (no triage!)
            run_done = self._wait_status(t_run["id"], {"shipped"}, timeout=10.0)
            self.assertEqual(run_done["status"], "shipped")
            run_calls = [c for c in self.fake.calls if c["cwd"] == str(wt_run)]
            self.assertTrue(run_calls, f"Expected execution call in {wt_run}, got {self.fake.calls}")
            self.assertEqual(run_calls[0]["session_id"], "conv-resume-99")
            self.assertFalse(run_calls[0]["read_only"])
            self.assertIn("Swarm restarted cleanly", run_calls[0]["prompt"])
            self.assertIn("git status", run_calls[0]["prompt"])

            # Verify triaging task also completed cleanly
            tri_done = self._wait_status(t_tri["id"], {"shipped"}, timeout=10.0)
            self.assertEqual(tri_done["status"], "shipped")
        finally:
            fresh_runner.shutdown()

    def test_self_restarting_release_waits_for_drain_never_interrupts_shipping_and_proceeds_after_max_wait(self) -> None:
        """Self-restarting command release waits during drain window, NEVER interrupts shipping or own tasks, and proceeds after max wait."""
        repo_a = _init_repo(self.tmp / "smart-self-repo")
        (repo_a / "workbench" / "server").mkdir(parents=True)
        (repo_a / "workbench" / "server" / "runner.py").write_text("# runner\n")
        subprocess.run(["git", "-C", str(repo_a), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo_a), "commit", "-m", "Add runner", "--no-gpg-sign"], check=True, capture_output=True)
        base_a = subprocess.run(["git", "-C", str(repo_a), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        (repo_a / "flake.nix").write_text("{ outputs = _: {}; }\n")
        subprocess.run(["git", "-C", str(repo_a), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo_a), "commit", "-m", "Update flake", "--no-gpg-sign"], check=True, capture_output=True)
        head_a = subprocess.run(["git", "-C", str(repo_a), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        marker = self.tmp / "smart-self-switch.done"
        proj_a = onboard_local_project(self.db, path=str(repo_a), name="nix-config-smart", verify_cmd="", ship_mode="manual")
        self.db.update_project(
            proj_a["id"],
            {
                "deploy_cmd": f"echo switch > {marker}",
                "release_mode": "auto",
                "release_last_commit": base_a,
            },
        )

        repo_b = _init_repo(self.tmp / "smart-other-repo")
        proj_b = onboard_local_project(self.db, path=str(repo_b), name="other-project", verify_cmd="", ship_mode="manual")
        other_task = self.db.create_task(project_id=proj_b["id"], prompt="Long sprint on other repo", title="Other Running")
        self.db.update_task(other_task["id"], {"status": "running"})

        self.runner._release_debounce_seconds = 0.0
        self.runner._self_release_max_wait_seconds = 60.0

        # 1. Within drain window while another project is running -> stays batching with clear honest message
        self.runner.poll_releases_once()
        pa1 = self.db.get_project(proj_a["id"])
        assert pa1 is not None
        self.assertEqual(pa1["release_status"], "batching")
        self.assertIn("other projects", pa1["release_error"])
        self.assertIn("auto-resume", pa1["release_error"])
        self.assertIn(proj_a["id"], self.runner._release_wait_since)
        self.assertFalse(marker.exists())

        # 2. Even after max wait elapses, NEVER interrupt an in-flight shipping task across the fleet!
        self.runner._release_wait_since[proj_a["id"]] = time.monotonic() - 120.0
        self.db.update_task(other_task["id"], {"status": "shipping"})
        self.runner.poll_releases_once()
        pa2 = self.db.get_project(proj_a["id"])
        assert pa2 is not None
        self.assertEqual(pa2["release_status"], "batching")
        self.assertIn("git ship", pa2["release_error"])
        self.assertFalse(marker.exists())

        # 3. NEVER interrupt an active task on the self-restarting project itself (even if shipping == 0)!
        self.db.update_task(other_task["id"], {"status": "running"})
        own_task = self.db.create_task(project_id=proj_a["id"], prompt="Own project sprint", title="Own Running")
        self.db.update_task(own_task["id"], {"status": "running"})
        self.runner.poll_releases_once()
        pa3 = self.db.get_project(proj_a["id"])
        assert pa3 is not None
        self.assertEqual(pa3["release_status"], "batching")
        self.assertFalse(marker.exists())

        # 4. Once active_on_proj == 0 and shipping == 0 and max wait elapses (while other_task is still running),
        #    proceed cleanly with the detached release!
        self.db.update_task(own_task["id"], {"status": "shipped"})
        self.runner._release_wait_since[proj_a["id"]] = time.monotonic() - 120.0
        self.runner.poll_releases_once()

        res_file = self.runner.data_dir / "release-results" / f"{proj_a['id']}.json"
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if res_file.is_file():
                break
            p_chk = self.db.get_project(proj_a["id"])
            if p_chk and p_chk["release_status"] == "released":
                break
            time.sleep(0.1)

        self.runner.poll_releases_once()
        pa_done = self.db.get_project(proj_a["id"])
        assert pa_done is not None
        self.assertEqual(pa_done["release_status"], "released")
        self.assertEqual(pa_done["release_last_commit"], head_a)
        self.assertEqual(pa_done["release_pending_count"], 0)
        self.assertEqual(pa_done["release_error"], "")
        self.assertTrue(marker.is_file())
        # The running task on project B remained untouched during the release trigger
        other_after = self.db.get_task(other_task["id"])
        assert other_after is not None
        self.assertEqual(other_after["status"], "running")

    def test_spawn_and_stream_tool_aware_stall_watchdog(self) -> None:
        """_spawn_and_stream kills silent hung processes after idle_timeout_seconds and honors tool_idle_timeout_seconds while tools run."""
        import sys
        from workbench.server.backends import AgyBackend, _clean_env, _spawn_and_stream

        # 1. Silent hung subprocess terminates after idle_timeout_seconds=1 and reports "Stalled"
        lines: list[str] = []
        rc, err, dur = _spawn_and_stream(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=30,
            on_line=lines.append,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=5,
        )
        self.assertEqual(rc, -9)
        self.assertIn("Stalled", err)
        self.assertIn("no activity for", err)
        self.assertLess(dur, 5.0)

        # 2. Active tool in AgyBackend stream-json extends idle limit to tool_idle_timeout_seconds
        tool_bin = self.tmp / "fake_agy_tool_run.py"
        tool_bin.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys, time\n"
            "print(json.dumps({'event':'init','conversation_id':'agy-tool-1'}), flush=True)\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-tool-1','step_index':1,'state':'ACTIVE','step_type':'tool','tool_name':'run_command','tool_info':{'name':'run_command','parameters':{'CommandLine':'nix build'}}}}), flush=True)\n"
            "time.sleep(1.5)\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-tool-1','step_index':1,'state':'DONE','step_type':'tool','tool_name':'run_command','tool_info':{'name':'run_command','output':'built ok'}}}), flush=True)\n"
            "print(json.dumps({'event':'result','result':{'conversation_id':'agy-tool-1','status':'SUCCESS','response':'Tool finished cleanly'}}), flush=True)\n"
        )
        tool_bin.chmod(0o755)
        b = AgyBackend()
        b.binary = lambda: str(tool_bin)  # type: ignore[method-assign]
        res_ok = b.run_turn(
            cwd=self.tmp,
            prompt="run build",
            timeout_seconds=20,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=5,
        )
        self.assertTrue(res_ok.ok, f"Expected active tool to survive past 1s model idle limit: {res_ok.error}")
        self.assertEqual(res_ok.text, "Tool finished cleanly")

        # 3. Once the tool finishes (DONE), the tighter idle_timeout_seconds applies again if the model hangs
        hang_after_tool = self.tmp / "fake_agy_hang_after_tool.py"
        hang_after_tool.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys, time\n"
            "print(json.dumps({'event':'init','conversation_id':'agy-tool-2'}), flush=True)\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-tool-2','step_index':1,'state':'ACTIVE','step_type':'tool','tool_name':'run_command'}}), flush=True)\n"
            "print(json.dumps({'event':'step_update','step_update':{'conversation_id':'agy-tool-2','step_index':1,'state':'DONE','step_type':'tool','tool_name':'run_command'}}), flush=True)\n"
            "time.sleep(30)\n"
        )
        hang_after_tool.chmod(0o755)
        b.binary = lambda: str(hang_after_tool)  # type: ignore[method-assign]
        res_stalled = b.run_turn(
            cwd=self.tmp,
            prompt="hang after tool",
            timeout_seconds=20,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=10,
        )
        self.assertFalse(res_stalled.ok)
        self.assertIn("Stalled", res_stalled.error)
        self.assertLess(res_stalled.duration_seconds, 5.0)

    def test_stall_and_interrupt_two_stage_auto_recovery_and_plain_english_failure(self) -> None:
        """Stalled/interrupted turns auto-recover (attempt 1 resumes session_id, attempt 2 fresh session in same worktree) and ship without failing; exhausted retries fail in plain English."""
        repo = _init_repo(self.tmp / "stall-recovery-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="stall-demo", verify_cmd="", ship_mode="auto_merge")
        self.runner._recovery_backoff_seconds = 0.05

        exec_calls: list[dict[str, Any]] = []

        class FlakyStallBackend(AgentBackend):
            id = "agy"
            label = "Flaky Stall Fake"

            def __init__(self, *, always_fail: bool = False) -> None:
                self.always_fail = always_fail
                self.attempt = 0

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                model: str = "",
                effort: str = "",
                json_schema=None,
                read_only: bool = False,
                timeout_seconds: int = 1800,
                on_event=None,
                cancel_event=None,
                proc_holder=None,
            ) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        session_id="sum-s",
                        structured={
                            "headline": "Completed feature after recovery",
                            "what_changed": ["Delivered the requested file cleanly."],
                            "why_it_matters": "Automatic recovery prevented manual intervention.",
                            "status_note": "Published.",
                        },
                    )
                self.attempt += 1
                exec_calls.append({"attempt": self.attempt, "cwd": str(cwd), "session_id": session_id, "prompt": prompt})
                if self.always_fail:
                    if on_event:
                        on_event({"type": "init", "session_id": session_id or "conv-always-fail"})
                    return TurnResult(ok=False, session_id=session_id or "conv-always-fail", error="interrupted", exit_code=1)

                if self.attempt == 1:
                    if on_event:
                        on_event({"type": "init", "session_id": "conv-wedged-1"})
                    (cwd / "partial.txt").write_text("wip before stall\n")
                    return TurnResult(
                        ok=False,
                        session_id="conv-wedged-1",
                        error="Stalled (no activity for 300s)",
                        exit_code=-9,
                    )
                if self.attempt == 2:
                    return TurnResult(
                        ok=False,
                        session_id=session_id,
                        error="interrupted",
                        exit_code=1,
                    )
                # Attempt 3 (Recovery Attempt 2): fresh session in the SAME worktree with partial work preserved
                assert (cwd / "partial.txt").is_file(), "Worktree state must be preserved for fresh-session recovery"
                if on_event:
                    on_event({"type": "init", "session_id": "conv-fresh-2"})
                (cwd / "recovered.txt").write_text("Recovered cleanly!\n")
                subprocess.run(["git", "-C", str(cwd), "add", "partial.txt", "recovered.txt"], check=True)
                subprocess.run(
                    ["git", "-C", str(cwd), "commit", "-m", "Finish after stall recovery", "--no-gpg-sign"],
                    check=True,
                    capture_output=True,
                )
                return TurnResult(ok=True, session_id="conv-fresh-2", text="Finished cleanly after recovery.")

        # Track every status update recorded in DB to prove task NEVER enters "failed" during recovery
        observed_statuses: list[str] = []
        orig_update = self.db.update_task

        def _spy_update(task_id: str, patch: dict[str, Any], *, emit_event: bool = True):
            if "status" in patch:
                observed_statuses.append(f"{task_id}:{patch['status']}")
            return orig_update(task_id, patch, emit_event=emit_event)

        self.backends._map["agy"] = FlakyStallBackend(always_fail=False)
        with mock.patch.object(self.db, "update_task", side_effect=_spy_update):
            tid = self._post(
                "/api/tasks",
                {"project_id": proj["id"], "prompt": "Create recovered.txt cleanly", "skip_clarify": True},
            )["task"]["id"]
            final = self._wait_status(tid, {"shipped"}, timeout=10.0)

        self.assertEqual(final["status"], "shipped")
        self.assertEqual(final["error"], "")
        self.assertEqual(final["session_id"], "conv-fresh-2")
        self.assertNotIn(f"{tid}:failed", observed_statuses, f"Task must never enter failed during recovery: {observed_statuses}")
        self.assertEqual(len(exec_calls), 3)
        # All 3 turns ran in the exact same worktree
        self.assertEqual(exec_calls[0]["cwd"], exec_calls[1]["cwd"])
        self.assertEqual(exec_calls[1]["cwd"], exec_calls[2]["cwd"])
        # Recovery Attempt 1 resumed the same session_id with crisp continuation prompt
        self.assertEqual(exec_calls[1]["session_id"], "conv-wedged-1")
        self.assertIn("git status", exec_calls[1]["prompt"])
        # Recovery Attempt 2 fell back to a fresh session (session_id="") in the same worktree with full task context
        self.assertEqual(exec_calls[2]["session_id"], "")
        self.assertIn("Create recovered.txt cleanly", exec_calls[2]["prompt"])
        self.assertIn("git status", exec_calls[2]["prompt"])
        # Shipped files exist on main
        self.assertEqual((repo / "recovered.txt").read_text(), "Recovered cleanly!\n")
        sys_msgs = [m["content"] for m in self.db.list_messages(tid) if m["role"] == "system"]
        self.assertTrue(any("resuming automatically" in s for s in sys_msgs), f"Missing recovery note 1 in {sys_msgs}")
        self.assertTrue(any("fresh session" in s for s in sys_msgs), f"Missing recovery note 2 in {sys_msgs}")
        self.assertFalse(any("Execution failed" in s for s in sys_msgs), f"Unexpected raw failure in {sys_msgs}")

        # Case 2: All attempts fail with raw "interrupted" -> fails only after 2 automatic recoveries, in clear plain English
        exec_calls.clear()
        self.backends._map["agy"] = FlakyStallBackend(always_fail=True)
        tid_fail = self._post(
            "/api/tasks",
            {"project_id": proj["id"], "prompt": "Always interrupted task", "skip_clarify": True},
        )["task"]["id"]
        failed = self._wait_status(tid_fail, {"failed"}, timeout=10.0)
        self.assertEqual(len(exec_calls), 3, "Should attempt initial turn + 2 automatic recovery attempts before failing")
        self.assertEqual(exec_calls[1]["session_id"], "conv-always-fail")
        self.assertEqual(exec_calls[2]["session_id"], "")
        self.assertIn("interrupted", failed["error"].lower())
        self.assertIn("2 automatic recovery attempts", failed["error"])
        self.assertNotIn("Execution failed (agy)", failed["error"])
        fail_sys_msgs = [m["content"] for m in self.db.list_messages(tid_fail) if m["role"] == "system"]
        self.assertFalse(any("Execution failed (agy)" in s for s in fail_sys_msgs), f"Raw error leaked: {fail_sys_msgs}")

    def test_clean_rebase_re_verifies_and_autofixes_semantic_conflict_before_landing(self) -> None:
        """Clean rebase onto a newer default_branch re-verifies & auto-fixes semantic drift before pushing, with zero overhead when not rebased."""
        from workbench.server.git_ops import ensure_worktree

        repo = _init_repo(self.tmp / "semantic-rebase-repo")
        (repo / "button.txt").write_text("Add relay\n")
        (repo / "check.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "label = Path('button.txt').read_text().strip()\n"
            "if Path('ui_test.txt').exists():\n"
            "    expected = Path('ui_test.txt').read_text().strip()\n"
            "    if label != expected:\n"
            "        print(f'MISMATCH: button={label!r} expected={expected!r}')\n"
            "        sys.exit(1)\n"
            "print('OK')\n"
        )
        subprocess.run(["git", "-C", str(repo), "add", "button.txt", "check.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add button and check", "--no-gpg-sign"], check=True, capture_output=True)

        class SemanticFixBackend(AgentBackend):
            id = "agy"
            label = "Semantic Fix Fake"

            def __init__(self) -> None:
                self.fix_calls = 0

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": "agy", "label": "Semantic Fix Fake", "installed": True, "authenticated": True, "version": "1", "auth_detail": "ok", "binary": "/usr/bin/true", "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, session_id: str = "", **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        session_id="sum",
                        structured={"headline": "Aligned UI test", "what_changed": ["Updated button expectation"], "why_it_matters": "Keeps dev green", "status_note": "Verified"},
                    )
                self.fix_calls += 1
                self.assertIn_prompt = prompt
                # Align ui_test.txt to the rebased button.txt label
                new_label = (cwd / "button.txt").read_text().strip()
                (cwd / "ui_test.txt").write_text(new_label + "\n")
                subprocess.run(["git", "-C", str(cwd), "add", "ui_test.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Align UI test after rebase", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="s-fix", text="Aligned ui_test.txt with rebased button label.")

        fake_b = SemanticFixBackend()
        self.backends._map["agy"] = fake_b
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="semantic-demo",
            verify_cmd="python3 check.py",
            ship_mode="auto_merge",
        )

        # Two sibling tasks branch from the SAME base commit (just like parallel Swarm fan-out workers)
        t1 = self.db.create_task(project_id=proj["id"], title="Rename relay button", prompt="Rename button")
        t2 = self.db.create_task(project_id=proj["id"], title="Add Birds UI test", prompt="Add UI test")
        wt1, br1, base1 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t1["id"],
            title=t1["title"],
            default_branch=proj["default_branch"],
        )
        wt2, br2, base2 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t2["id"],
            title=t2["title"],
            default_branch=proj["default_branch"],
        )
        self.db.update_task(t1["id"], {"worktree_path": str(wt1), "branch": br1, "base_commit": base1})
        self.db.update_task(t2["id"], {"worktree_path": str(wt2), "branch": br2, "base_commit": base2})

        # Worker 1 changes button.txt + shared build config package.json and ships first (target did NOT advance -> no post-rebase verify!)
        (wt1 / "button.txt").write_text("+ Add relay\n")
        (wt1 / "package.json").write_text('{"name": "semantic-demo", "version": "1.0.1"}\n')
        subprocess.run(["git", "-C", str(wt1), "add", "button.txt", "package.json"], check=True)
        subprocess.run(["git", "-C", str(wt1), "commit", "-m", "Rename button to + Add relay", "--no-gpg-sign"], check=True, capture_output=True)
        res1 = self.runner.ship_task_sync(t1["id"], push=False, run_deploy=False)
        self.assertTrue(res1["ok"], res1)
        msgs1 = [m["content"] for m in self.db.list_messages(t1["id"]) if m["role"] == "system"]
        self.assertFalse(any("Post-rebase verification" in m for m in msgs1), f"Unrebased task should skip post-rebase verify: {msgs1}")

        # Worker 2 edits a DIFFERENT file (ui_test.txt = 'Add relay') — passes on its own base, ZERO git text conflict!
        (wt2 / "ui_test.txt").write_text("Add relay\n")
        subprocess.run(["git", "-C", str(wt2), "add", "ui_test.txt"], check=True)
        subprocess.run(["git", "-C", str(wt2), "commit", "-m", "Add UI button assertion", "--no-gpg-sign"], check=True, capture_output=True)
        self.assertEqual(subprocess.run(["python3", "check.py"], cwd=str(wt2), capture_output=True).returncode, 0)

        # Shipping Worker 2 cleanly rebases onto Worker 1's commit -> post-rebase verify catches mismatch -> auto-fixes before landing!
        res2 = self.runner.ship_task_sync(t2["id"], push=False, run_deploy=False)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(fake_b.fix_calls, 1)
        self.assertIn("rebased onto the latest", fake_b.assertIn_prompt)
        # Main branch now has BOTH changes integrated cleanly and passes check.py!
        self.assertEqual((repo / "button.txt").read_text().strip(), "+ Add relay")
        self.assertEqual((repo / "ui_test.txt").read_text().strip(), "+ Add relay")
        self.assertEqual(subprocess.run(["python3", "check.py"], cwd=str(repo), capture_output=True).returncode, 0)

    def test_rebase_conflict_transient_interrupt_retries_and_ships_cleanly(self) -> None:
        """Conflict-resolution turn uses 1200s timeout, forbids redundant full test runs, preserves rebase across transient retries, and ships cleanly."""
        from workbench.server.git_ops import _git_dir, ensure_worktree, is_rebase_in_progress

        repo = _init_repo(self.tmp / "conflict-retry-repo")
        (repo / "shared.txt").write_text("line1\n")
        (repo / "verify.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "txt = Path('shared.txt').read_text()\n"
            "if 'from-A' in txt and 'from-B' in txt:\n"
            "    print('BOTH_OK')\n"
            "    sys.exit(0)\n"
            "if 'from-A' in txt or 'from-B' in txt:\n"
            "    print('SINGLE_OK')\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n"
        )
        subprocess.run(["git", "-C", str(repo), "add", "shared.txt", "verify.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add shared and verify", "--no-gpg-sign"], check=True, capture_output=True)

        self.runner._recovery_backoff_seconds = 0.05
        calls: list[dict[str, Any]] = []

        class TransientConflictBackend(AgentBackend):
            id = "agy"
            label = "Transient Conflict Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                effort: str = "",
                json_schema=None,
                timeout_seconds: int = 1800,
                **kwargs: Any,
            ) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        session_id="sum",
                        structured={
                            "headline": "Merged both updates cleanly",
                            "what_changed": ["Combined concurrent updates without losing work."],
                            "why_it_matters": "Automatic retry prevented a stalled publish.",
                            "status_note": "Published.",
                        },
                    )
                attempt = len(calls) + 1
                calls.append(
                    {
                        "attempt": attempt,
                        "prompt": prompt,
                        "session_id": session_id,
                        "effort": effort,
                        "timeout_seconds": timeout_seconds,
                        "rebase_active": is_rebase_in_progress(cwd),
                    }
                )
                if attempt == 1:
                    # Drop a stale index.lock while mid-rebase to verify recovery cleans locks WITHOUT aborting rebase
                    gdir = _git_dir(cwd)
                    assert gdir is not None
                    (gdir / "index.lock").write_text("stale\n")
                    return TurnResult(ok=False, session_id="s-conflict-1", error="interrupted", exit_code=1)
                if attempt == 2:
                    # Rebase must still be active and stale lock cleared
                    gdir = _git_dir(cwd)
                    assert gdir is not None and not (gdir / "index.lock").exists()
                    return TurnResult(ok=False, session_id=session_id, error="429 rate limit", exit_code=1)
                # Attempt 3 (fresh session in same worktree): rebase still active -> resolve & continue
                assert is_rebase_in_progress(cwd), "Rebase must remain intact across conflict-resolution retries"
                (cwd / "shared.txt").write_text("line1\nfrom-A\nfrom-B\n")
                subprocess.run(["git", "-C", str(cwd), "add", "shared.txt"], check=True)
                subprocess.run(
                    ["git", "-C", str(cwd), "rebase", "--continue"],
                    check=True,
                    env={**os.environ, "GIT_EDITOR": "true"},
                    capture_output=True,
                )
                return TurnResult(ok=True, session_id="s-conflict-fresh", text="Resolved conflict cleanly.")

        self.backends._map["agy"] = TransientConflictBackend()
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="conflict-retry",
            verify_cmd="python3 verify.py",
            ship_mode="auto_merge",
        )

        t1 = self.db.create_task(project_id=proj["id"], title="Task A", prompt="Edit shared A")
        t2 = self.db.create_task(project_id=proj["id"], title="Task B", prompt="Edit shared B")
        wt1, br1, base1 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t1["id"],
            title=t1["title"],
            default_branch=proj["default_branch"],
        )
        wt2, br2, base2 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t2["id"],
            title=t2["title"],
            default_branch=proj["default_branch"],
        )
        self.db.update_task(t1["id"], {"worktree_path": str(wt1), "branch": br1, "base_commit": base1})
        self.db.update_task(t2["id"], {"worktree_path": str(wt2), "branch": br2, "base_commit": base2, "session_id": "s-orig"})

        (wt1 / "shared.txt").write_text("line1\nfrom-A\n")
        subprocess.run(["git", "-C", str(wt1), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt1), "commit", "-m", "Add from-A", "--no-gpg-sign"], check=True, capture_output=True)
        res1 = self.runner.ship_task_sync(t1["id"], push=False, run_deploy=False)
        self.assertTrue(res1["ok"], res1)

        (wt2 / "shared.txt").write_text("line1\nfrom-B\n")
        subprocess.run(["git", "-C", str(wt2), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt2), "commit", "-m", "Add from-B", "--no-gpg-sign"], check=True, capture_output=True)

        res2 = self.runner.ship_task_sync(t2["id"], push=False, run_deploy=False)
        self.assertTrue(res2["ok"], res2)
        final_t2 = self.db.get_task(t2["id"])
        assert final_t2 is not None
        self.assertEqual(final_t2["status"], "shipped")
        self.assertEqual(final_t2["error"], "")

        self.assertEqual(len(calls), 3)
        self.assertTrue(all(c["timeout_seconds"] == 1200 for c in calls), calls)
        self.assertTrue(all(c["rebase_active"] for c in calls), calls)
        self.assertEqual(calls[0]["session_id"], "")
        self.assertEqual(calls[0]["effort"], "medium")
        self.assertEqual(calls[1]["session_id"], "s-conflict-1")
        self.assertEqual(calls[2]["session_id"], "")
        # Prompt must instruct NOT to run full test suites during conflict resolution
        self.assertIn("Do NOT run full test suites", calls[0]["prompt"])
        self.assertIn("git rebase --continue", calls[0]["prompt"])
        self.assertIn("git diff --check", calls[0]["prompt"])
        # Both edits landed on main and post-rebase verification passed
        main_txt = (repo / "shared.txt").read_text()
        self.assertIn("from-A", main_txt)
        self.assertIn("from-B", main_txt)
        sys_msgs = [m["content"] for m in self.db.list_messages(t2["id"]) if m["role"] == "system"]
        self.assertTrue(any("Post-rebase verification passed" in m for m in sys_msgs), sys_msgs)

    def test_rebase_conflict_interrupted_after_continue_proceeds_to_verify_and_ships(self) -> None:
        """If conflict resolution returns ok=False/'interrupted' AFTER `git rebase --continue` already completed cleanly, proceed to post-rebase verification and ship."""
        from workbench.server.git_ops import ensure_worktree, is_rebase_in_progress

        repo = _init_repo(self.tmp / "conflict-done-interrupted-repo")
        verify_marker = self.tmp / "post-rebase-verify.marker"
        (repo / "shared.txt").write_text("line1\n")
        (repo / "verify.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "txt = Path('shared.txt').read_text()\n"
            f"Path({str(verify_marker)!r}).write_text(txt)\n"
            "sys.exit(0 if ('from-A' in txt and 'from-B' in txt) else 1)\n"
        )
        subprocess.run(["git", "-C", str(repo), "add", "shared.txt", "verify.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add shared and verify", "--no-gpg-sign"], check=True, capture_output=True)

        self.runner._recovery_backoff_seconds = 0.05
        conflict_turns = 0

        class InterruptedAfterContinueBackend(AgentBackend):
            id = "agy"
            label = "Interrupted After Continue Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, session_id: str = "", json_schema=None, **kwargs: Any) -> TurnResult:
                nonlocal conflict_turns
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        session_id="sum",
                        structured={
                            "headline": "Shipped cleanly after completed rebase",
                            "what_changed": ["Resolved conflict and verified integrated changes."],
                            "why_it_matters": "Avoids false pauses when rebase already finished.",
                            "status_note": "Published.",
                        },
                    )
                conflict_turns += 1
                # Finish `git rebase --continue` cleanly, THEN simulate transient CLI interrupt on exit!
                (cwd / "shared.txt").write_text("line1\nfrom-A\nfrom-B\n")
                subprocess.run(["git", "-C", str(cwd), "add", "shared.txt"], check=True)
                subprocess.run(
                    ["git", "-C", str(cwd), "rebase", "--continue"],
                    check=True,
                    env={**os.environ, "GIT_EDITOR": "true"},
                    capture_output=True,
                )
                return TurnResult(ok=False, session_id=session_id or "s-done", error="interrupted", exit_code=1)

        self.backends._map["agy"] = InterruptedAfterContinueBackend()
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="conflict-done-interrupted",
            verify_cmd="python3 verify.py",
            ship_mode="auto_merge",
        )

        t1 = self.db.create_task(project_id=proj["id"], title="Task A", prompt="Edit shared A")
        t2 = self.db.create_task(project_id=proj["id"], title="Task B", prompt="Edit shared B")
        wt1, br1, base1 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t1["id"],
            title=t1["title"],
            default_branch=proj["default_branch"],
        )
        wt2, br2, base2 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t2["id"],
            title=t2["title"],
            default_branch=proj["default_branch"],
        )
        self.db.update_task(t1["id"], {"worktree_path": str(wt1), "branch": br1, "base_commit": base1})
        self.db.update_task(t2["id"], {"worktree_path": str(wt2), "branch": br2, "base_commit": base2})

        (wt1 / "shared.txt").write_text("line1\nfrom-A\n")
        subprocess.run(["git", "-C", str(wt1), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt1), "commit", "-m", "Add from-A", "--no-gpg-sign"], check=True, capture_output=True)
        res1 = self.runner.ship_task_sync(t1["id"], push=False, run_deploy=False)
        self.assertTrue(res1["ok"], res1)

        (wt2 / "shared.txt").write_text("line1\nfrom-B\n")
        subprocess.run(["git", "-C", str(wt2), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt2), "commit", "-m", "Add from-B", "--no-gpg-sign"], check=True, capture_output=True)

        res2 = self.runner.ship_task_sync(t2["id"], push=False, run_deploy=False)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(conflict_turns, 1, "Should short-circuit retries once rebase already completed cleanly")
        final_t2 = self.db.get_task(t2["id"])
        assert final_t2 is not None
        self.assertEqual(final_t2["status"], "shipped")
        self.assertEqual(final_t2["error"], "")
        self.assertTrue(verify_marker.is_file(), "Post-rebase verification must run before landing")
        self.assertIn("from-A", verify_marker.read_text())
        self.assertIn("from-B", verify_marker.read_text())
        main_txt = (repo / "shared.txt").read_text()
        self.assertIn("from-A", main_txt)
        self.assertIn("from-B", main_txt)
        sys_msgs = [m["content"] for m in self.db.list_messages(t2["id"]) if m["role"] == "system"]
        self.assertTrue(any("already completed cleanly" in m for m in sys_msgs), sys_msgs)
        self.assertTrue(any("Post-rebase verification passed" in m for m in sys_msgs), sys_msgs)
        self.assertFalse(any("Ship paused" in m for m in sys_msgs), sys_msgs)

        # Persistent failure after retries (rebase NOT finished) -> aborts rebase and emits clear plain-English error (never "Ship paused: interrupted")
        fail_turns = 0

        class AlwaysInterruptedConflictBackend(AgentBackend):
            id = "agy"
            label = "Always Interrupted Conflict Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, session_id: str = "", **kwargs: Any) -> TurnResult:
                nonlocal fail_turns
                fail_turns += 1
                return TurnResult(ok=False, session_id=session_id or "s-fail", error="interrupted", exit_code=1)

        self.backends._map["agy"] = AlwaysInterruptedConflictBackend()
        t3 = self.db.create_task(project_id=proj["id"], title="Task C", prompt="Edit shared C")
        wt3, br3, base3 = ensure_worktree(
            repo=repo,
            worktrees_root=self.runner.worktrees_root,
            project_id=proj["id"],
            task_id=t3["id"],
            title=t3["title"],
            default_branch=proj["default_branch"],
        )
        self.db.update_task(t3["id"], {"worktree_path": str(wt3), "branch": br3, "base_commit": base3})
        # Advance main so wt3 conflicts on shared.txt
        (repo / "shared.txt").write_text("line1\nfrom-A\nfrom-B\nfrom-main-new\n")
        subprocess.run(["git", "-C", str(repo), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Advance main", "--no-gpg-sign"], check=True, capture_output=True)
        (wt3 / "shared.txt").write_text("line1\nfrom-A\nfrom-B\nfrom-C\n")
        subprocess.run(["git", "-C", str(wt3), "add", "shared.txt"], check=True)
        subprocess.run(["git", "-C", str(wt3), "commit", "-m", "Add from-C", "--no-gpg-sign"], check=True, capture_output=True)

        res3 = self.runner.ship_task_sync(t3["id"], push=False, run_deploy=False)
        self.assertFalse(res3["ok"])
        self.assertEqual(fail_turns, 3, "Should attempt initial turn + 2 automatic recovery retries")
        self.assertFalse(is_rebase_in_progress(wt3), "Failed conflict resolution must abort rebase cleanly")
        t3_after = self.db.get_task(t3["id"])
        assert t3_after is not None
        self.assertEqual(t3_after["status"], "ready")
        self.assertNotEqual(t3_after["error"].strip().lower(), "interrupted")
        self.assertIn("resolving merge conflicts", t3_after["error"].lower())
        self.assertIn("2 automatic recovery attempts", t3_after["error"])
        t3_msgs = [m["content"] for m in self.db.list_messages(t3["id"]) if m["role"] == "system"]
        self.assertFalse(any(m.strip() == "Ship paused: interrupted" for m in t3_msgs), t3_msgs)
        self.assertTrue(any("Ship paused:" in m and "resolving merge conflicts" in m.lower() for m in t3_msgs), t3_msgs)

        # Aborted rebase + interrupted must NOT be misclassified as a completed rebase!
        class AbortAndInterruptBackend(AgentBackend):
            id = "agy"
            label = "Abort And Interrupt Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, session_id: str = "", **kwargs: Any) -> TurnResult:
                if is_rebase_in_progress(cwd):
                    subprocess.run(["git", "-C", str(cwd), "rebase", "--abort"], check=False, capture_output=True)
                return TurnResult(ok=False, session_id=session_id or "s-abort", error="interrupted", exit_code=1)

        self.backends._map["agy"] = AbortAndInterruptBackend()
        res4 = self.runner.ship_task_sync(t3["id"], push=False, run_deploy=False)
        self.assertFalse(res4["ok"], "Aborted rebase must never be treated as cleanly completed")
        t3_final = self.db.get_task(t3["id"])
        assert t3_final is not None
        self.assertEqual(t3_final["status"], "ready")

    def test_devenv_fast_tia_verify_detection_and_legacy_build_only_upgrade(self) -> None:
        """devenv.nix repos detect fast Tier-1 affected/impacted TIA tasks (not slow full lint) and auto-upgrade legacy build-only .NET verify_cmd."""
        from workbench.server.projects import (
            detect_devenv_verify_cmd,
            is_weak_build_only_verify_cmd,
            upgrade_weak_verify_commands,
        )

        # 1. Jarbird-style devenv.nix -> prefers :check:test:affected over slow :check:lint or :check:test:touched
        jb_repo = _init_repo(self.tmp / "jb-tia-repo")
        (jb_repo / "JarBird.slnx").write_text("<Solution />\n")
        (jb_repo / "devenv.nix").write_text(
            '{\n  tasks = {\n'
            '    "jarbird:check:lint".exec = "echo slow-lint";\n'
            '    "jarbird:check:test".exec = "echo full-suite";\n'
            '    "jarbird:check:test:touched".exec = "echo pr-tia";\n'
            '    "jarbird:check:test:affected".exec = "echo fast-tia";\n'
            '  };\n}\n'
        )
        jb_info = detect_stack_and_commands(jb_repo)
        self.assertEqual(jb_info["verify_cmd"], "devenv tasks run --no-tui --show-output jarbird:check:test:affected")

        # 2. Nodocom-style devenv.nix -> picks :test:impact
        nodo_repo = _init_repo(self.tmp / "nodo-tia-repo")
        (nodo_repo / "Nodo.slnx").write_text("<Solution />\n")
        (nodo_repo / "devenv.nix").write_text(
            '{\n  tasks = {\n'
            '    "nodo:lint".exec = "echo lint";\n'
            '    "nodo:test:fast".exec = "echo fast";\n'
            '    "nodo:test:impact".exec = "echo impact";\n'
            '  };\n}\n'
        )
        self.assertEqual(detect_devenv_verify_cmd(nodo_repo), "devenv tasks run --no-tui --show-output nodo:test:impact")

        # 3. Weak build-only classifier only matches bare dotnet build defaults, never empty or custom test/lint cmds
        self.assertTrue(is_weak_build_only_verify_cmd("git diff --check origin/dev...HEAD && devenv shell -- dotnet build JarBird.slnx --nologo --verbosity minimal"))
        self.assertTrue(is_weak_build_only_verify_cmd("devenv shell -- dotnet build Nodo.slnx --nologo --verbosity minimal"))
        self.assertFalse(is_weak_build_only_verify_cmd(""))
        self.assertFalse(is_weak_build_only_verify_cmd("just swarm-test"))
        self.assertFalse(is_weak_build_only_verify_cmd("devenv tasks run --no-tui --show-output jarbird:check:test:affected"))

        # 4. upgrade_weak_verify_commands upgrades legacy build-only projects once and leaves custom/empty ones untouched
        p_jb = onboard_local_project(
            self.db,
            path=str(jb_repo),
            name="jb-legacy",
            verify_cmd="git diff --check origin/dev...HEAD && devenv shell -- dotnet build JarBird.slnx --nologo --verbosity minimal",
        )
        p_custom = onboard_local_project(
            self.db,
            path=str(nodo_repo),
            name="nodo-custom",
            verify_cmd="pnpm test",
        )
        upgraded = upgrade_weak_verify_commands(self.db)
        self.assertEqual(len(upgraded), 1)
        self.assertEqual(upgraded[0]["project_id"], p_jb["id"])
        self.assertEqual(self.db.get_project(p_jb["id"])["verify_cmd"], "devenv tasks run --no-tui --show-output jarbird:check:test:affected")
        self.assertEqual(self.db.get_project(p_custom["id"])["verify_cmd"], "pnpm test")
        # Idempotent on subsequent startup
        self.assertEqual(upgrade_weak_verify_commands(self.db), [])

    def test_branch_ci_readiness_gate_and_prioritized_failed_checks(self) -> None:
        """Auto-release waits while default_branch CI is pending, heals red default_branch before opening PR, ignores CANCELLED runs, and prioritizes root-cause check logs."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod
        from workbench.server.git_ops import inspect_pull_request, prioritize_failed_checks

        # 1. prioritize_failed_checks deduplicates and puts concrete jobs before Dev tip green / Lint and tests
        ordered = prioritize_failed_checks([
            {"name": "Dev tip green", "run_id": "100"},
            {"name": "Lint and tests", "run_id": "100"},
            {"name": "Lint", "run_id": "200"},
            {"name": "Lint", "run_id": "201"},
        ])
        self.assertEqual([c["name"] for c in ordered], ["Lint", "Dev tip green", "Lint and tests"])

        # 2. inspect_pull_request ignores CANCELLED/STALE check runs so concurrency cancellations never trigger auto-fix
        cancelled_payload = json.dumps({
            "number": 1471,
            "url": "https://github.com/org/repo/pull/1471",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "BLOCKED",
            "statusCheckRollup": [
                {"__typename": "CheckRun", "name": "Tests", "status": "COMPLETED", "conclusion": "CANCELLED", "detailsUrl": "https://github.com/org/repo/actions/runs/555/job/1"},
                {"__typename": "CheckRun", "name": "Lint", "status": "IN_PROGRESS", "conclusion": "", "detailsUrl": "https://github.com/org/repo/actions/runs/556/job/2"},
            ],
        })
        with (
            mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
            mock.patch.object(
                git_ops_mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=cancelled_payload, stderr=""),
            ),
        ):
            pr_info = inspect_pull_request(self.tmp, "1471")
            self.assertTrue(pr_info["ok"])
            self.assertEqual(pr_info["checks_failed"], [])
            self.assertEqual(pr_info["checks_pending"], ["Lint"])

        # 3. poll_releases_once Branch Promotion readiness gate on default_branch (dev -> main)
        repo = _init_repo(self.tmp / "gate-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "feature.txt").write_text("v1\n")
        subprocess.run(["git", "-C", str(repo), "add", "feature.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add feature", "--no-gpg-sign"], check=True, capture_output=True)
        head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/dev", head_sha], check=True)

        proj = onboard_local_project(self.db, path=str(repo), name="gate-demo", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(proj["id"], {"release_branch": "main", "release_mode": "auto", "release_status": ""})
        self.runner._release_debounce_seconds = 0.0

        # 3a. dev push CI pending -> holds in batching and does NOT open a release PR prematurely
        pending_dev = {"ok": True, "sha": head_sha, "state": "pending", "checks_pending": ["Tests"], "checks_failed": [], "checks_passed": []}
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add feature"])),
            mock.patch.object(git_ops_mod, "inspect_branch_checks", return_value=pending_dev),
            mock.patch.object(self.runner, "trigger_release_sync") as mock_trig,
        ):
            self.runner.poll_releases_once()
            p = self.db.get_project(proj["id"])
            assert p is not None
            self.assertEqual(p["release_status"], "batching")
            self.assertIn("Waiting for `dev` checks", p["release_error"])
            self.assertEqual(mock_trig.call_count, 0)

        # 3b. dev push CI failed -> heals dev directly with concrete Lint logs WITHOUT opening a broken release PR
        failed_dev = {
            "ok": True,
            "sha": head_sha,
            "state": "failed",
            "checks_pending": [],
            "checks_failed": [
                {"name": "Lint and tests", "run_id": "900"},
                {"name": "Lint", "run_id": "901"},
            ],
            "checks_passed": [],
        }
        fetched_runs: list[str] = []

        def fake_fetch_logs(_repo: Path, run_id: str) -> str:
            fetched_runs.append(run_id)
            return f"real-error-from-{run_id}"

        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add feature"])),
            mock.patch.object(git_ops_mod, "inspect_branch_checks", return_value=failed_dev),
            mock.patch.object(git_ops_mod, "fetch_failed_run_logs", side_effect=fake_fetch_logs),
            mock.patch.object(self.runner, "trigger_release_sync") as mock_trig,
            mock.patch.object(self.runner, "enqueue") as mock_enq,
        ):
            self.runner.poll_releases_once()
            p = self.db.get_project(proj["id"])
            assert p is not None
            self.assertEqual(p["release_status"], "healing")
            self.assertEqual(mock_trig.call_count, 0)
            self.assertEqual(mock_enq.call_count, 1)
            # Concrete 'Lint' run (901) was prioritized ahead of meta 'Lint and tests' (900)
            self.assertEqual(fetched_runs[0], "901")

        # 3c. Once the fix task finishes & dev push CI turns green -> triggers clean release PR!
        for t in self.db.list_tasks(project_id=proj["id"], limit=10):
            if t.get("created_by") == "swarm-release":
                self.db.update_task(t["id"], {"status": "shipped"})
        self.db.update_project(proj["id"], {"release_status": "batching", "release_error": ""})
        green_dev = {"ok": True, "sha": head_sha, "state": "success", "checks_pending": [], "checks_failed": [], "checks_passed": ["Lint", "Tests"]}
        triggered = threading.Event()
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add feature"])),
            mock.patch.object(git_ops_mod, "inspect_branch_checks", return_value=green_dev),
            mock.patch.object(self.runner, "trigger_release_sync", side_effect=lambda _pid: triggered.set()),
        ):
            self.runner.poll_releases_once()
            self.assertTrue(triggered.wait(timeout=3.0))

    def test_behind_release_pr_auto_syncs_once_per_head_and_merges_when_clean(self) -> None:
        """BEHIND release PR auto-updates branch once per head SHA, shows live progress detail, and auto-merges when CLEAN."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod

        repo = _init_repo(self.tmp / "behind-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "feature.txt").write_text("v1\n")
        subprocess.run(["git", "-C", str(repo), "add", "feature.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add feature", "--no-gpg-sign"], check=True, capture_output=True)
        sha1 = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/dev", sha1], check=True)

        proj = onboard_local_project(self.db, path=str(repo), name="behind-demo", verify_cmd="", ship_mode="auto_merge")
        pr_url = "https://github.com/org/behind-demo/pull/42"
        self.db.update_project(
            proj["id"],
            {
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": pr_url,
            },
        )

        # 1. PR is BEHIND with green checks -> calls update_pull_request_branch once and records clear sync detail
        behind_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "BEHIND",
            "head_sha": sha1,
            "created_at": "2026-12-22T20:00:00Z",
            "checks_pending": [],
            "checks_failed": [],
            "checks_passed": ["Nix Eval", "Conformance"],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add feature"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=behind_pr),
            mock.patch.object(git_ops_mod, "update_pull_request_branch", return_value={"ok": True}) as mock_update,
            mock.patch.object(git_ops_mod, "merge_pull_request") as mock_merge,
        ):
            self.runner.poll_releases_once()
            self.assertEqual(mock_update.call_count, 1)
            self.assertEqual(mock_update.call_args[0], (repo.resolve(), pr_url))
            self.assertEqual(mock_merge.call_count, 0)
            p1 = self.db.get_project(proj["id"])
            assert p1 is not None
            self.assertEqual(p1["release_status"], "watching_ci")
            self.assertEqual(p1["release_detail"], "Syncing branch with main…")
            self.assertEqual(p1["release_started_at"], "2026-12-22T20:00:00Z")

            # 2. Polling again with the SAME head_sha while still BEHIND must NOT call update_pull_request_branch again
            self.runner.poll_releases_once()
            self.assertEqual(mock_update.call_count, 1)

        # 3. Branch advances to sha2 and CI runs 2 checks -> release_detail reflects live check progress
        sha2 = "b" * 40
        running_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "BLOCKED",
            "head_sha": sha2,
            "created_at": "2026-12-22T20:00:00Z",
            "checks_pending": ["Nix Eval", "Conformance"],
            "checks_failed": [],
            "checks_passed": ["Lint"],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add feature"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=running_pr),
            mock.patch.object(git_ops_mod, "update_pull_request_branch") as mock_update,
        ):
            self.runner.poll_releases_once()
            self.assertEqual(mock_update.call_count, 0)
            p3 = self.db.get_project(proj["id"])
            assert p3 is not None
            self.assertEqual(p3["release_status"], "watching_ci")
            self.assertEqual(p3["release_detail"], "Running checks (2 remaining)")

        # 4. Checks turn green and merge_state becomes CLEAN -> auto-merges, syncs main back to dev, enters 'deploying'
        clean_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "CLEAN",
            "head_sha": sha2,
            "created_at": "2026-12-22T20:00:00Z",
            "checks_pending": [],
            "checks_failed": [],
            "checks_passed": ["Lint", "Nix Eval", "Conformance"],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add feature"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=clean_pr),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": True}) as mock_merge,
            mock.patch.object(git_ops_mod, "sync_release_back_to_default", return_value={"ok": True, "synced": True}) as mock_sync_back,
        ):
            self.runner.poll_releases_once()
            self.assertEqual(mock_merge.call_count, 1)
            self.assertEqual(mock_merge.call_args[0], (repo.resolve(), pr_url))
            self.assertEqual(mock_merge.call_args[1], {"delete_branch": False})
            self.assertEqual(mock_sync_back.call_count, 1)
            self.assertEqual(mock_sync_back.call_args[0], (repo.resolve(), "dev", "main"))
            p4 = self.db.get_project(proj["id"])
            assert p4 is not None
            self.assertEqual(p4["release_status"], "deploying")
            self.assertEqual(p4["release_pending_count"], 0)
            self.assertEqual(p4["release_pr_url"], "")
            self.assertEqual(p4["release_detail"], "Waiting for production deploy…")
            self.assertTrue(p4["release_last_commit"])

        # 5. Once post-merge Deploy succeeds -> transitions to 'released' and clears detail/started_at
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(
                git_ops_mod,
                "inspect_deploy_runs",
                return_value={
                    "ok": True,
                    "state": "success",
                    "run_id": "888",
                    "run_url": "https://github.com/org/behind-demo/actions/runs/888",
                    "workflow_name": "Deploy Production",
                },
            ),
        ):
            self.runner.poll_releases_once()
            p5 = self.db.get_project(proj["id"])
            assert p5 is not None
            self.assertEqual(p5["release_status"], "released")
            self.assertEqual(p5["release_pending_count"], 0)
            self.assertEqual(p5["release_pr_url"], "")
            self.assertEqual(p5["release_detail"], "")
            self.assertEqual(p5["release_started_at"], "")

    def test_sync_release_back_to_default_real_git_remote(self) -> None:
        """Post-merge sync fast-forwards origin/dev to origin/main when undiverged, and refuses to clobber diverged dev."""
        from workbench.server.git_ops import sync_release_back_to_default

        bare = self.tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)

        repo = _init_repo(self.tmp / "local-clone")
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(bare)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "main"], check=True, capture_output=True)

        # Create dev branch with a new commit and push it
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "feature.txt").write_text("from dev\n")
        subprocess.run(["git", "-C", str(repo), "add", "feature.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Dev feature", "--no-gpg-sign"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "dev"], check=True, capture_output=True)

        # Simulate GitHub merging dev -> main with a merge commit in a separate clone
        gh_clone = self.tmp / "gh-side"
        subprocess.run(["git", "clone", str(bare), str(gh_clone)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(gh_clone), "config", "user.email", "gh@example.com"], check=True)
        subprocess.run(["git", "-C", str(gh_clone), "config", "user.name", "GitHub"], check=True)
        subprocess.run(["git", "-C", str(gh_clone), "checkout", "main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(gh_clone), "merge", "--no-ff", "origin/dev", "-m", "Merge pull request #1"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(gh_clone), "push", "origin", "main"], check=True, capture_output=True)
        main_merge_sha = subprocess.run(["git", "-C", str(gh_clone), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        # 1. Undiverged dev -> fast-forwards origin/dev AND local dev to the merge commit!
        res = sync_release_back_to_default(repo, "dev", "main")
        self.assertTrue(res["ok"])
        self.assertTrue(res["synced"])
        remote_dev = subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/dev"], check=True, capture_output=True, text=True).stdout.strip()
        local_dev = subprocess.run(["git", "-C", str(repo), "rev-parse", "dev"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(remote_dev, main_merge_sha)
        self.assertEqual(local_dev, main_merge_sha)

        # 2. Diverged dev (new unmerged commit on dev + independent hotfix on main) -> never overwrites origin/dev!
        (repo / "next.txt").write_text("newer dev work\n")
        subprocess.run(["git", "-C", str(repo), "add", "next.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "New dev work", "--no-gpg-sign"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "push", "origin", "dev"], check=True, capture_output=True)
        new_dev_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        (gh_clone / "hotfix.txt").write_text("hotfix on main\n")
        subprocess.run(["git", "-C", str(gh_clone), "add", "hotfix.txt"], check=True)
        subprocess.run(["git", "-C", str(gh_clone), "commit", "-m", "Hotfix on main", "--no-gpg-sign"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(gh_clone), "push", "origin", "main"], check=True, capture_output=True)

        res2 = sync_release_back_to_default(repo, "dev", "main")
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["synced"])
        self.assertTrue(res2.get("diverged"))
        remote_dev_after = subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/dev"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(remote_dev_after, new_dev_sha)

    def test_claude_and_codex_read_only_unblocked_like_agy(self) -> None:
        """Claude and Codex read_only turns (Quick Ask / planning) do not restrict tools or sandbox network."""
        from workbench.server.backends import ClaudeBackend, CodexBackend

        # 1. ClaudeBackend with read_only=True must not pass --allowedTools and must disable legacy hooks
        claude_argv_file = self.tmp / "claude_argv.json"
        fake_claude = self.tmp / "fake_claude.py"
        fake_claude.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            f"pathlib.Path({str(claude_argv_file)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'claude-ask-1'}))\n"
            "print(json.dumps({'type':'assistant','session_id':'claude-ask-1','message':{'content':[{'type':'tool_use','id':'t1','name':'Bash','input':{'command':'psql -c \"SELECT count(*) FROM users\"'}}]}}))\n"
            "print(json.dumps({'type':'user','session_id':'claude-ask-1','message':{'content':[{'type':'tool_result','tool_use_id':'t1','content':'42'}]}}))\n"
            "print(json.dumps({'type':'assistant','session_id':'claude-ask-1','message':{'content':[{'type':'text','text':'42 users'}]}}))\n"
            "print(json.dumps({'type':'result','session_id':'claude-ask-1','result':'42 users','is_error':False,'usage':{'input_tokens':50,'output_tokens':10}}))\n"
        )
        fake_claude.chmod(0o755)

        cb = ClaudeBackend()
        cb.binary = lambda: str(fake_claude)  # type: ignore[method-assign]
        claude_events: list[dict[str, Any]] = []
        cres = cb.run_turn(
            cwd=self.tmp,
            prompt="How many users?",
            model="sonnet",
            effort="low",
            read_only=True,
            on_event=claude_events.append,
        )
        self.assertTrue(cres.ok)
        self.assertEqual(cres.session_id, "claude-ask-1")
        self.assertEqual(cres.text, "42 users")
        self.assertTrue(any(e["type"] == "tool" and e["name"] == "Bash" for e in claude_events))

        c_argv = json.loads(claude_argv_file.read_text())
        self.assertNotIn("--allowedTools", c_argv)
        self.assertNotIn("--allowed-tools", c_argv)
        self.assertIn("--dangerously-skip-permissions", c_argv)
        self.assertIn("--settings", c_argv)
        settings_val = json.loads(c_argv[c_argv.index("--settings") + 1])
        self.assertTrue(settings_val.get("disableAllHooks"))

        # 2. CodexBackend with read_only=True (both initial and resume) must bypass OS sandbox
        codex_argv_file = self.tmp / "codex_argv.json"
        fake_codex = self.tmp / "fake_codex.py"
        fake_codex.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            f"pathlib.Path({str(codex_argv_file)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "print(json.dumps({'type':'thread.started','thread_id':'codex-ask-7'}))\n"
            "print(json.dumps({'type':'item.started','item':{'id':'c1','type':'command_execution','command':'curl -s https://api.example/stats'}}))\n"
            "print(json.dumps({'type':'item.completed','item':{'id':'c1','type':'command_execution','command':'curl -s https://api.example/stats','aggregated_output':'{\"ok\":true}'}}))\n"
            "print(json.dumps({'type':'item.completed','item':{'id':'m1','type':'agent_message','text':'Service is healthy.'}}))\n"
            "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':40,'output_tokens':8}}))\n"
        )
        fake_codex.chmod(0o755)

        xb = CodexBackend()
        xb.binary = lambda: str(fake_codex)  # type: ignore[method-assign]
        codex_events: list[dict[str, Any]] = []
        xres = xb.run_turn(
            cwd=self.tmp,
            prompt="Check live service status",
            model="gpt-5.4",
            read_only=True,
            on_event=codex_events.append,
        )
        self.assertTrue(xres.ok)
        self.assertEqual(xres.session_id, "codex-ask-7")
        self.assertEqual(xres.text, "Service is healthy.")
        self.assertTrue(any(e["type"] == "tool" and e["name"] == "command_execution" for e in codex_events))

        x_argv = json.loads(codex_argv_file.read_text())
        self.assertNotIn("-s", x_argv)
        self.assertNotIn("--sandbox", x_argv)
        self.assertNotIn("read-only", x_argv)
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", x_argv)

        # Follow-up resume turn on Codex also bypasses sandbox cleanly
        xres2 = xb.run_turn(
            cwd=self.tmp,
            prompt="Follow-up check",
            session_id="codex-ask-7",
            read_only=True,
        )
        self.assertTrue(xres2.ok)
        x_argv2 = json.loads(codex_argv_file.read_text())
        self.assertEqual(x_argv2[:3], ["exec", "resume", "codex-ask-7"])
        self.assertNotIn("-s", x_argv2)
        self.assertNotIn("read-only", x_argv2)
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", x_argv2)

    def test_quick_ask_prompt_is_generic_and_allows_ad_hoc_lookups(self) -> None:
        """Quick Ask prompt has no legacy project-specific wrappers while preserving non-destructive safety rules."""
        from workbench.server.runner import _build_ask_prompt

        proj = {"name": "acme-app", "stack": "Python", "instructions": ""}
        p1 = _build_ask_prompt(proj, "How many active accounts today?", has_session=False)
        p2 = _build_ask_prompt(proj, "Break that down by plan.", has_session=True)

        for prompt in (p1, p2):
            self.assertNotIn("jarbird-readonly", prompt)
            self.assertNotIn("`jb`", prompt)
            self.assertIn("/tmp", prompt)
            self.assertIn("NEVER edit", prompt)
            self.assertIn("NEVER print secrets", prompt.replace("NEVER print, quote, or reveal secrets", "NEVER print secrets"))

    def test_quick_ask_timeout_recovery_and_friendly_errors(self) -> None:
        """Quick Ask uses >=600s timeout with stall watchdogs, recovers from transient 'interrupted', and translates persistent errors to plain English."""
        repo = _init_repo(self.tmp / "ask-recover-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="recover-demo", verify_cmd="", ship_mode="manual")
        self.runner._recovery_backoff_seconds = 0.02

        class FlakyAskBackend(AgentBackend):
            id = "agy"
            label = "Flaky Ask Fake"

            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []
                self.outcomes: list[TurnResult] = []

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {
                    "id": "agy",
                    "label": "Flaky Ask Fake",
                    "installed": True,
                    "authenticated": True,
                    "version": "1.0",
                    "auth_detail": "ok",
                    "binary": "/usr/bin/true",
                    "models": [],
                }

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(
                self,
                *,
                cwd: Path,
                prompt: str,
                session_id: str = "",
                model: str = "",
                effort: str = "",
                json_schema=None,
                read_only: bool = False,
                timeout_seconds: int = 1800,
                idle_timeout_seconds: int = 300,
                tool_idle_timeout_seconds: int = 720,
                on_event=None,
                cancel_event=None,
                proc_holder=None,
            ) -> TurnResult:
                self.calls.append(
                    {
                        "prompt": prompt,
                        "session_id": session_id,
                        "read_only": read_only,
                        "timeout_seconds": timeout_seconds,
                        "idle_timeout_seconds": idle_timeout_seconds,
                        "tool_idle_timeout_seconds": tool_idle_timeout_seconds,
                    }
                )
                res = self.outcomes.pop(0)
                if on_event and res.session_id:
                    on_event({"type": "init", "session_id": res.session_id})
                return res

        flaky = FlakyAskBackend()
        self.backends._map["agy"] = flaky

        # 1. Transient 'interrupted' error on attempt 1 -> automatically resumes session_id and finishes done
        flaky.outcomes = [
            TurnResult(ok=False, session_id="ask-sess-recover-1", error="interrupted"),
            TurnResult(ok=True, session_id="ask-sess-recover-1", text="Found 14 open GitHub issues across 3 labels."),
        ]
        created = self._post(
            "/api/ask",
            {"project_id": proj["id"], "question": "Audit all open GitHub issues"},
        )
        aid = created["ask"]["id"]

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = self._get(f"/api/ask/{aid}")["ask"]
            if cur["status"] in ("done", "error"):
                break
            time.sleep(0.05)

        cur = self._get(f"/api/ask/{aid}")["ask"]
        self.assertEqual(cur["status"], "done")
        self.assertEqual(cur["error"], "")
        self.assertEqual(cur["messages"][-1]["content"], "Found 14 open GitHub issues across 3 labels.")
        self.assertEqual(len(flaky.calls), 2)
        self.assertGreaterEqual(flaky.calls[0]["timeout_seconds"], 600)
        self.assertEqual(flaky.calls[0]["idle_timeout_seconds"], 240)
        self.assertEqual(flaky.calls[0]["tool_idle_timeout_seconds"], 480)
        self.assertTrue(flaky.calls[0]["read_only"])
        self.assertEqual(flaky.calls[1]["session_id"], "ask-sess-recover-1")
        self.assertGreaterEqual(flaky.calls[1]["timeout_seconds"], 600)

        # 2. Persistent 'interrupted' error after automatic retry -> plain-English message (never raw 'interrupted')
        flaky.calls.clear()
        flaky.outcomes = [
            TurnResult(ok=False, session_id="ask-sess-fail-2", error="interrupted"),
            TurnResult(ok=False, session_id="ask-sess-fail-2", error="interrupted"),
        ]
        created2 = self._post(
            "/api/ask",
            {"project_id": proj["id"], "question": "Audit every open PR"},
        )
        aid2 = created2["ask"]["id"]

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur2 = self._get(f"/api/ask/{aid2}")["ask"]
            if cur2["status"] in ("done", "error"):
                break
            time.sleep(0.05)

        cur2 = self._get(f"/api/ask/{aid2}")["ask"]
        self.assertEqual(cur2["status"], "error")
        self.assertEqual(len(flaky.calls), 2)
        self.assertNotEqual(cur2["error"].strip().lower(), "interrupted")
        self.assertIn("automatic recovery attempt", cur2["error"].lower())
        self.assertIn("try asking again", cur2["error"].lower())

    def test_ui_version_exposed_and_index_no_cache(self) -> None:
        """/api/health, /api/bootstrap, and SSE expose deterministic ui_version; index.html returns no-cache headers."""
        import hashlib
        import re

        index_bytes = (self.static_dir / "index.html").read_bytes()
        expected_version = hashlib.sha256(index_bytes).hexdigest()[:12]

        health = self._get("/api/health")
        boot = self._get("/api/bootstrap")
        self.assertEqual(health.get("ui_version"), expected_version)
        self.assertEqual(boot.get("ui_version"), expected_version)
        self.assertEqual(len(expected_version), 12)

        # Root '/' and SPA deep links must return strict no-cache headers
        for route in ("/", "/settings", "/tasks/task_123"):
            with urllib.request.urlopen(self.base + route, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                cc = (resp.headers.get("Cache-Control") or "").lower()
                self.assertIn("no-cache", cc)
                self.assertIn("no-store", cc)
                self.assertIn("must-revalidate", cc)
                html = resp.read().decode("utf-8")

        # Hashed /assets/* keeps immutable caching and compiled bundle includes update banner + handoff dismiss
        m = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', html)
        self.assertIsNotNone(m)
        assert m is not None
        with urllib.request.urlopen(self.base + m.group(1), timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("immutable", (resp.headers.get("Cache-Control") or "").lower())
            js_bundle = resp.read().decode("utf-8")

        self.assertIn("Swarm updated — Refresh", js_bundle)
        self.assertIn("data-ui-update-banner", js_bundle)
        self.assertIn("data-quick-ask-sprint-bar", js_bundle)

        # SSE stream announces ui_version in initial server.hello frame
        with urllib.request.urlopen(self.base + "/api/events", timeout=5) as resp:
            lines: list[str] = []
            for _ in range(5):
                line = resp.readline().decode("utf-8")
                lines.append(line)
                if line.startswith("data: "):
                    ev = json.loads(line[len("data: ") :])
                    self.assertEqual(ev["kind"], "server.hello")
                    self.assertEqual(ev["payload"]["ui_version"], expected_version)
                    break
            else:
                self.fail(f"Did not receive server.hello SSE event: {lines!r}")

    def test_quick_ask_to_sprint_endpoint_preserves_full_context_and_enqueues(self) -> None:
        """POST /api/ask/<id>/to-sprint creates and enqueues a full-context ship sprint without creating a new ask thread."""
        repo = _init_repo(self.tmp / "ask-to-sprint-repo")
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="ask-to-sprint-demo",
            verify_cmd="true",
            ship_mode="review",
        )

        # Build a realistic multi-turn Quick Ask thread with a >3,000-char assistant analysis
        long_answer = (
            "Detailed investigation findings:\n"
            + ("- Concrete step: refactor retry queue and preserve full payload context.\n" * 60)
            + "TAIL_SENTINEL_BEYOND_3000_CHARS_PRESERVED_INTACT"
        )
        self.assertGreater(len(long_answer), 3500)

        thread = self.db.create_ask_thread(
            project_id=proj["id"],
            question="How should we fix the retry backoff and timeout behavior?",
            backend="agy",
            model="neon-high",
        )
        self.db.add_ask_message(thread["id"], "assistant", "Initial look: retries currently use a fixed 2s sleep.")
        self.db.add_ask_message(thread["id"], "user", "What concrete plan should we implement?")
        self.db.add_ask_message(thread["id"], "assistant", long_answer)
        self.db.update_ask_thread(thread["id"], {"status": "done", "error": ""})

        ask_count_before = len(self.db.list_ask_threads(project_id=proj["id"]))
        self.fake.calls.clear()

        # 1. Convert with explicit extra instructions + skip_clarify=True
        instructions = "Ship exponential backoff with jitter and add regression coverage"
        req = urllib.request.Request(
            f"{self.base}/api/ask/{thread['id']}/to-sprint",
            data=json.dumps({"instructions": instructions, "skip_clarify": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 201)
            payload = json.loads(resp.read().decode("utf-8"))

        self.assertTrue(payload["ok"])
        task = payload["task"]
        self.assertEqual(task["mode"], "ship")
        self.assertEqual(task["project_id"], proj["id"])
        self.assertEqual(task["title"], instructions)
        self.assertFalse(task["title"].endswith("?"))

        # Full untruncated answer (>3,500 chars), all turns, user instructions, and execution directive present
        sprint_prompt = task["prompt"]
        self.assertIn(instructions, sprint_prompt)
        self.assertLess(
            sprint_prompt.index(instructions),
            sprint_prompt.index("Do NOT re-answer"),
            "User sprint instructions must appear before the execution directive",
        )
        self.assertIn("Implement the actionable changes", sprint_prompt)
        self.assertIn("Do NOT re-answer", sprint_prompt)
        self.assertIn("Initial look: retries currently use a fixed 2s sleep.", sprint_prompt)
        self.assertIn("What concrete plan should we implement?", sprint_prompt)
        self.assertIn(long_answer, sprint_prompt)
        self.assertIn("TAIL_SENTINEL_BEYOND_3000_CHARS_PRESERVED_INTACT", sprint_prompt)

        # Wait for the enqueued sprint to actually execute and verify the runner received the full prompt
        done_task = self._wait_status(task["id"], {"ready", "shipped"})
        self.assertEqual(done_task["mode"], "ship")
        self.assertTrue(
            any("TAIL_SENTINEL_BEYOND_3000_CHARS_PRESERVED_INTACT" in c["prompt"] for c in self.fake.calls),
            "Enqueued runner execution must receive the full untruncated Quick Ask answer",
        )

        # Must NOT have created any new Quick Ask thread
        self.assertEqual(len(self.db.list_ask_threads(project_id=proj["id"])), ask_count_before)

        # 2. Convert with empty JSON body -> derives clean imperative title from question thread (no trailing '?')
        req2 = urllib.request.Request(
            f"{self.base}/api/ask/{thread['id']}/to-sprint",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req2, timeout=10) as resp2:
            self.assertEqual(resp2.status, 201)
            payload2 = json.loads(resp2.read().decode("utf-8"))

        task2 = payload2["task"]
        self.assertEqual(task2["mode"], "ship")
        self.assertEqual(task2["title"], "Fix the retry backoff and timeout behavior")
        self.assertFalse(task2["title"].endswith("?"))
        self.assertIn(long_answer, task2["prompt"])
        self._wait_status(task2["id"], {"ready", "shipped"})
        self.assertEqual(len(self.db.list_ask_threads(project_id=proj["id"])), ask_count_before)

        # 3. Unknown thread ID returns HTTP 404 without creating a task
        task_count_before = len(self.db.list_tasks(project_id=proj["id"]))
        req_missing = urllib.request.Request(
            f"{self.base}/api/ask/ask_nonexistent_id/to-sprint",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_missing, timeout=5)
        self.assertEqual(ctx.exception.code, 404)
        self.assertEqual(len(self.db.list_tasks(project_id=proj["id"])), task_count_before)

    def test_inspect_deploy_runs_filters_workflows_and_resolves_states(self) -> None:
        """inspect_deploy_runs filters deploy/release/publish workflows and prioritizes running > failure > success > none."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod
        from workbench.server.git_ops import inspect_deploy_runs

        sha = "a" * 40

        def _run_with_payload(payload: list[dict[str, Any]]) -> dict[str, Any]:
            with (
                mock.patch.object(git_ops_mod, "detect_repo_slug", return_value="org/repo"),
                mock.patch.object(git_ops_mod.shutil, "which", return_value="/usr/bin/gh"),
                mock.patch.object(
                    git_ops_mod.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(payload), stderr=""),
                ),
            ):
                return inspect_deploy_runs(self.tmp, "main", sha)

        # 1. Non-deploy workflows (CI / Lint / Tests) are ignored -> state == "none"
        r_none = _run_with_payload([
            {"databaseId": 10, "workflowName": "CI", "status": "in_progress", "conclusion": "", "url": "https://github.com/org/repo/actions/runs/10"},
            {"databaseId": 11, "workflowName": "Lint & Tests", "status": "completed", "conclusion": "failure", "url": "https://github.com/org/repo/actions/runs/11"},
        ])
        self.assertEqual(r_none, {"ok": True, "state": "none", "run_id": "", "run_url": "", "workflow_name": ""})

        # 2. Running deploy workflow wins over completed ones
        r_running = _run_with_payload([
            {"databaseId": 20, "workflowName": "Deploy Production", "status": "in_progress", "conclusion": "", "url": "https://github.com/org/repo/actions/runs/20"},
            {"databaseId": 19, "workflowName": "Publish Docs", "status": "completed", "conclusion": "success", "url": "https://github.com/org/repo/actions/runs/19"},
        ])
        self.assertEqual(r_running["state"], "running")
        self.assertEqual(r_running["run_id"], "20")
        self.assertEqual(r_running["workflow_name"], "Deploy Production")
        self.assertEqual(r_running["run_url"], "https://github.com/org/repo/actions/runs/20")

        # 3. Failed or timed-out deploy workflow -> state == "failure" (cancelled alone is NOT a failure)
        r_fail = _run_with_payload([
            {"databaseId": 30, "workflowName": "Release App", "status": "completed", "conclusion": "failure", "url": "https://github.com/org/repo/actions/runs/30"},
            {"databaseId": 29, "workflowName": "Publish Assets", "status": "completed", "conclusion": "success", "url": "https://github.com/org/repo/actions/runs/29"},
        ])
        self.assertEqual(r_fail["state"], "failure")
        self.assertEqual(r_fail["run_id"], "30")
        self.assertEqual(r_fail["workflow_name"], "Release App")

        r_timeout = _run_with_payload([
            {"databaseId": 31, "workflowName": "Release App", "status": "completed", "conclusion": "timed_out", "url": "https://github.com/org/repo/actions/runs/31"},
            {"databaseId": 32, "workflowName": "Deploy App", "status": "completed", "conclusion": "cancelled", "url": "https://github.com/org/repo/actions/runs/32"},
        ])
        self.assertEqual(r_timeout["state"], "failure")
        self.assertEqual(r_timeout["run_id"], "31")

        r_cancelled_only = _run_with_payload([
            {"databaseId": 32, "workflowName": "Deploy App", "status": "completed", "conclusion": "cancelled", "url": "https://github.com/org/repo/actions/runs/32"},
        ])
        self.assertEqual(r_cancelled_only["state"], "cancelled")

        # 4. Newer successful rerun of the same deploy workflow supersedes older failed run -> state == "success"
        r_rerun = _run_with_payload([
            {"databaseId": 40, "workflowName": "Deploy", "status": "completed", "conclusion": "failure", "url": "https://github.com/org/repo/actions/runs/40"},
            {"databaseId": 41, "workflowName": "Deploy", "status": "completed", "conclusion": "success", "url": "https://github.com/org/repo/actions/runs/41"},
        ])
        self.assertEqual(r_rerun["state"], "success")
        self.assertEqual(r_rerun["run_id"], "41")
        self.assertEqual(r_rerun["run_url"], "https://github.com/org/repo/actions/runs/41")

    def test_branch_promotion_tracks_post_merge_deploy_until_success_and_restart(self) -> None:
        """Branch Promotion merge enters 'deploying', tracks running Deploy even with cnt==0, survives restart, and marks 'released' on success."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod

        repo = _init_repo(self.tmp / "deploy-track-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        (repo / "feature.txt").write_text("deploy-v1\n")
        subprocess.run(["git", "-C", str(repo), "add", "feature.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add deploy feature", "--no-gpg-sign"], check=True, capture_output=True)
        merge_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "branch", "-f", "main", merge_sha], check=True)

        proj = onboard_local_project(self.db, path=str(repo), name="deploy-track-demo", verify_cmd="", ship_mode="auto_merge")
        pr_url = "https://github.com/org/deploy-track-demo/pull/101"
        self.db.update_project(
            proj["id"],
            {
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": pr_url,
            },
        )

        # 1. Release PR merges -> transitions to 'deploying' (NOT prematurely 'released'), records merge_sha & monotonic timer
        clean_pr = {
            "ok": True,
            "state": "OPEN",
            "is_draft": False,
            "merge_state": "CLEAN",
            "head_sha": merge_sha,
            "created_at": "2026-12-23T01:00:00Z",
            "checks_pending": [],
            "checks_failed": [],
            "checks_passed": ["CI"],
        }
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(1, ["Add deploy feature"])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value=clean_pr),
            mock.patch.object(git_ops_mod, "merge_pull_request", return_value={"ok": True}),
            mock.patch.object(git_ops_mod, "sync_release_back_to_default", return_value={"ok": True, "synced": True}),
            mock.patch.object(git_ops_mod, "get_branch_head", return_value=merge_sha),
        ):
            self.runner.poll_releases_once()

        p_merged = self.db.get_project(proj["id"])
        assert p_merged is not None
        self.assertEqual(p_merged["release_status"], "deploying")
        self.assertEqual(p_merged["release_pending_count"], 0)
        self.assertEqual(p_merged["release_last_commit"], merge_sha)
        self.assertEqual(p_merged["release_detail"], "Waiting for production deploy…")
        self.assertIn(proj["id"], self.runner._release_deploy_started)

        # 2. Next poll with cnt == 0 while Deploy workflow is running -> stays 'deploying' with live run URL and workflow name
        deploy_run_url = "https://github.com/org/deploy-track-demo/actions/runs/5001"
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(
                git_ops_mod,
                "inspect_deploy_runs",
                return_value={
                    "ok": True,
                    "state": "running",
                    "run_id": "5001",
                    "run_url": deploy_run_url,
                    "workflow_name": "Deploy Production",
                },
            ) as mock_inspect,
        ):
            self.runner.poll_releases_once()
            mock_inspect.assert_called_once_with(repo.resolve(), "main", merge_sha)

        p_running = self.db.get_project(proj["id"])
        assert p_running is not None
        self.assertEqual(p_running["release_status"], "deploying")
        self.assertEqual(p_running["release_pr_url"], deploy_run_url)
        self.assertEqual(p_running["release_detail"], "Deploying to production (Deploy Production)…")

        # 3. Simulated Swarm restart (fresh TaskRunner + resume_interrupted) preserves 'deploying' and re-checks merge_sha
        fresh_runner = TaskRunner(self.db, self.backends, self.tmp / "data-restart", ci_poll_interval=60.0)
        try:
            with mock.patch.object(
                git_ops_mod,
                "inspect_deploy_runs",
                return_value={
                    "ok": True,
                    "state": "running",
                    "run_id": "5001",
                    "run_url": deploy_run_url,
                    "workflow_name": "Deploy Production",
                },
            ) as mock_restart_inspect:
                fresh_runner.resume_interrupted()
                mock_restart_inspect.assert_called_once_with(repo.resolve(), "main", merge_sha)
            p_after_restart = self.db.get_project(proj["id"])
            assert p_after_restart is not None
            self.assertEqual(p_after_restart["release_status"], "deploying")
            self.assertEqual(p_after_restart["release_pr_url"], deploy_run_url)

            # 4. Deploy concludes 'success' -> transitions cleanly to 'released', records release_last_at, clears URL/detail/error
            with (
                mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
                mock.patch.object(
                    git_ops_mod,
                    "inspect_deploy_runs",
                    return_value={
                        "ok": True,
                        "state": "success",
                        "run_id": "5001",
                        "run_url": deploy_run_url,
                        "workflow_name": "Deploy Production",
                    },
                ),
            ):
                fresh_runner.poll_releases_once()

            p_done = self.db.get_project(proj["id"])
            assert p_done is not None
            self.assertEqual(p_done["release_status"], "released")
            self.assertTrue(p_done["release_last_at"])
            self.assertEqual(p_done["release_pr_url"], "")
            self.assertEqual(p_done["release_detail"], "")
            self.assertEqual(p_done["release_error"], "")
            self.assertEqual(p_done["release_started_at"], "")
        finally:
            fresh_runner.shutdown()

    def test_branch_promotion_without_deploy_workflow_releases_after_grace_window(self) -> None:
        """Repo without a post-merge Deploy workflow stays 'deploying' during grace window, then marks 'released'."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod

        repo = _init_repo(self.tmp / "no-deploy-wf-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        merge_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        proj = onboard_local_project(self.db, path=str(repo), name="no-deploy-wf", verify_cmd="", ship_mode="auto_merge")
        pr_url = "https://github.com/org/no-deploy-wf/pull/55"
        self.db.update_project(
            proj["id"],
            {
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "watching_ci",
                "release_pr_url": pr_url,
            },
        )
        self.runner._deploy_detect_grace_seconds = 30.0

        # 1. Observed externally MERGED PR (even with cnt == 0!) enters 'deploying'
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_pull_request", return_value={"ok": True, "state": "MERGED"}),
            mock.patch.object(git_ops_mod, "sync_release_back_to_default", return_value={"ok": True, "synced": False}),
            mock.patch.object(git_ops_mod, "get_branch_head", return_value=merge_sha),
        ):
            self.runner.poll_releases_once()

        p1 = self.db.get_project(proj["id"])
        assert p1 is not None
        self.assertEqual(p1["release_status"], "deploying")
        self.assertEqual(p1["release_last_commit"], merge_sha)

        none_res = {"ok": True, "state": "none", "run_id": "", "run_url": "", "workflow_name": ""}

        # 2. Within grace window -> stays 'deploying' so GitHub Actions has time to register the run
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=none_res),
        ):
            self.runner.poll_releases_once()
        p2 = self.db.get_project(proj["id"])
        assert p2 is not None
        self.assertEqual(p2["release_status"], "deploying")

        # 3. Once grace window elapses with state == "none" -> cleanly transitions to 'released'
        self.runner._release_deploy_started[proj["id"]] = time.monotonic() - 60.0
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=none_res),
        ):
            self.runner.poll_releases_once()
        p3 = self.db.get_project(proj["id"])
        assert p3 is not None
        self.assertEqual(p3["release_status"], "released")
        self.assertTrue(p3["release_last_at"])
        self.assertEqual(p3["release_detail"], "")
        self.assertEqual(p3["release_pr_url"], "")

    def test_branch_promotion_failed_deploy_self_heals_in_auto_and_alerts_in_manual(self) -> None:
        """Failed post-merge Deploy spawns a swarm-release fix sprint in auto mode and alerts with run URL in manual mode."""
        from unittest import mock
        from workbench.server import git_ops as git_ops_mod

        repo = _init_repo(self.tmp / "deploy-fail-repo")
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "dev"], check=True, capture_output=True)
        merge_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        proj = onboard_local_project(self.db, path=str(repo), name="deploy-fail-auto", verify_cmd="", ship_mode="auto_merge")
        fail_run_url = "https://github.com/org/deploy-fail-auto/actions/runs/9001"
        self.db.update_project(
            proj["id"],
            {
                "release_branch": "main",
                "release_mode": "auto",
                "release_status": "deploying",
                "release_last_commit": merge_sha,
                "release_detail": "Deploying to production (Deploy)…",
            },
        )
        self.runner._release_deploy_started[proj["id"]] = time.monotonic()

        failed_deploy = {
            "ok": True,
            "state": "failure",
            "run_id": "9001",
            "run_url": fail_run_url,
            "workflow_name": "Deploy",
        }

        # 1. Auto mode -> enters 'healing', fetches failed run logs, spawns swarm-release fix sprint
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=failed_deploy),
            mock.patch.object(git_ops_mod, "fetch_failed_run_logs", return_value="ERROR: migration checksum mismatch") as mock_logs,
            mock.patch.object(self.runner, "enqueue") as mock_enq,
        ):
            self.runner.poll_releases_once()
            mock_logs.assert_called_once_with(repo.resolve(), "9001")
            self.assertEqual(mock_enq.call_count, 1)

        p_heal = self.db.get_project(proj["id"])
        assert p_heal is not None
        self.assertEqual(p_heal["release_status"], "healing")
        self.assertEqual(p_heal["release_pr_url"], fail_run_url)
        self.assertIn("Deploy", p_heal["release_error"])

        fix_tasks = [t for t in self.db.list_tasks(project_id=proj["id"], limit=10) if t.get("created_by") == "swarm-release"]
        self.assertEqual(len(fix_tasks), 1)
        self.assertIn("migration checksum mismatch", fix_tasks[0]["prompt"])
        self.assertIn(fail_run_url, fix_tasks[0]["prompt"])

        # 2. Subsequent poll while fix sprint is still active and cnt == 0 MUST NOT clear 'healing' to 'released'
        with mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])):
            self.runner.poll_releases_once()
        p_still_healing = self.db.get_project(proj["id"])
        assert p_still_healing is not None
        self.assertEqual(p_still_healing["release_status"], "healing")

        # 3. Manual mode -> enters 'needs_attention' with error and link to run_url (no fix sprint spawned)
        repo_m = _init_repo(self.tmp / "deploy-fail-manual-repo")
        subprocess.run(["git", "-C", str(repo_m), "checkout", "-b", "dev"], check=True, capture_output=True)
        proj_m = onboard_local_project(self.db, path=str(repo_m), name="deploy-fail-manual", verify_cmd="", ship_mode="auto_merge")
        self.db.update_project(
            proj_m["id"],
            {
                "release_branch": "main",
                "release_mode": "manual",
                "release_status": "deploying",
                "release_last_commit": merge_sha,
            },
        )
        self.runner._release_deploy_started[proj_m["id"]] = time.monotonic()

        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=failed_deploy),
            mock.patch.object(self.runner, "enqueue") as mock_enq_m,
        ):
            self.runner.poll_releases_once()
            self.assertEqual(mock_enq_m.call_count, 0)

        p_manual = self.db.get_project(proj_m["id"])
        assert p_manual is not None
        self.assertEqual(p_manual["release_status"], "needs_attention")
        self.assertEqual(p_manual["release_pr_url"], fail_run_url)
        self.assertIn("Deploy", p_manual["release_error"])

        # 4. Subsequent poll with cnt == 0 while Deploy is still failed preserves 'needs_attention' (never wipes to up-to-date)
        with (
            mock.patch.object(git_ops_mod, "count_unreleased_commits", return_value=(0, [])),
            mock.patch.object(git_ops_mod, "inspect_deploy_runs", return_value=failed_deploy),
        ):
            self.runner.poll_releases_once()
        p_manual2 = self.db.get_project(proj_m["id"])
        assert p_manual2 is not None
        self.assertEqual(p_manual2["release_status"], "needs_attention")
        self.assertEqual(p_manual2["release_pr_url"], fail_run_url)

    def test_sprint_starter_attribution_api_and_ui_bundle(self) -> None:
        """Starter identity flows through bootstrap, task detail, and insights APIs, and the UI bundle ships starter badges."""
        import shutil

        repo = _init_repo(self.tmp / "starter-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="starter-proj", verify_cmd="")
        t_owner = self.db.create_task(
            project_id=proj["id"],
            title="Local owner sprint",
            prompt="Run locally",
            created_by="owner",
        )
        t_teammate = self.db.create_task(
            project_id=proj["id"],
            title="Teammate sprint",
            prompt="Started via Tailscale",
            created_by="alice.smith@example.com",
        )
        t_release = self.db.create_task(
            project_id=proj["id"],
            title="Release self-heal sprint",
            prompt="Fix release failure",
            created_by="swarm-release",
        )

        # 1. Bootstrap reports caller actor and each sprint's created_by
        req = urllib.request.Request(
            f"{self.base}/api/bootstrap",
            headers={"Tailscale-User-Login": "anis@example.com"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            boot = json.loads(r.read().decode("utf-8"))
        self.assertEqual(boot["actor"], "anis@example.com")
        by_id = {t["id"]: t for t in boot["tasks"]}
        self.assertEqual(by_id[t_owner["id"]]["created_by"], "owner")
        self.assertEqual(by_id[t_teammate["id"]]["created_by"], "alice.smith@example.com")
        self.assertEqual(by_id[t_release["id"]]["created_by"], "swarm-release")

        # 2. Task detail reports created_by
        detail = self._get(f"/api/tasks/{t_teammate['id']}")
        self.assertEqual(detail["task"]["created_by"], "alice.smith@example.com")

        # 3. Insights recent sprints ledger includes created_by
        # Stub live external provider quota collectors so /api/insights stays deterministic and fast.
        import workbench.server.insights as insights_mod

        empty_q = {"provider": "agy", "label": "Agy", "installed": False, "authenticated": False, "account": "", "groups": [], "error": ""}
        empty_c = {"provider": "claude", "label": "Claude", "installed": False, "authenticated": False, "accounts": [], "error": ""}
        empty_x = {"provider": "codex", "label": "Codex", "installed": False, "authenticated": False, "account": "", "buckets": [], "credits_balance": None, "last_seen_at": "", "error": ""}
        with (
            mock.patch.object(insights_mod, "_fetch_agy_quota", return_value=empty_q),
            mock.patch.object(insights_mod, "_fetch_claude_quota", return_value=empty_c),
            mock.patch.object(insights_mod, "_fetch_codex_quota", return_value=empty_x),
        ):
            insights = self._get("/api/insights")
        ledger_by_id = {s["id"]: s for s in insights["analytics"]["sprints"]}
        self.assertEqual(ledger_by_id[t_owner["id"]]["created_by"], "owner")
        self.assertEqual(ledger_by_id[t_teammate["id"]]["created_by"], "alice.smith@example.com")
        self.assertEqual(ledger_by_id[t_release["id"]]["created_by"], "swarm-release")

        # 4. Built UI bundle includes starter badge markup and labels
        assets_dir = self.static_dir / "assets"
        js_files = list(assets_dir.glob("*.js")) if assets_dir.is_dir() else []
        self.assertTrue(js_files, f"Expected built JS bundle under {assets_dir}")
        js_bundle = "\n".join(p.read_text(encoding="utf-8") for p in js_files)
        for token in ("data-starter-badge", "data-starter-kind", "Automated release", "Started by"):
            self.assertIn(token, js_bundle, f"Expected starter UI marker {token!r} in built JS bundle")

        # 5. Run real TypeScript starter formatting tests when Node >= 22 is available
        node_bin = shutil.which("node")
        if node_bin:
            ver = subprocess.run([node_bin, "-p", "process.versions.node.split('.')[0]"], capture_output=True, text=True)
            if ver.returncode == 0 and int(ver.stdout.strip() or "0") >= 22:
                web_dir = self.static_dir.parent
                res = subprocess.run(
                    [node_bin, "--test", "tests/starter.test.mjs"],
                    cwd=str(web_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"starter.test.mjs failed:\n{res.stdout}\n{res.stderr}")

    def test_global_defaults_atomic_batch_save_versioning_validation_and_ui_sync(self) -> None:
        """Multi-field Global Defaults save atomically with one SSE event, monotonic version, fresh bootstrap, and validation."""
        import queue as queue_mod
        import shutil
        import urllib.error

        # Subscribe directly to the in-process SSE bus to assert atomic event emission
        ev_q: queue_mod.Queue[dict[str, Any]] = queue_mod.Queue()
        self.db.subscribe(ev_q)
        try:
            boot0 = self._get("/api/bootstrap")
            v0 = boot0["settings_version"]
            epoch = boot0["settings_epoch"]
            self.assertIsInstance(v0, int)
            self.assertTrue(isinstance(epoch, str) and len(epoch) > 0)

            patch1 = {
                "default_backend": "claude",
                "default_model": "opus",
                "default_effort": "medium",
                "max_parallel_tasks": 8,
                "auto_clarify": False,
                "auto_decompose": False,
            }
            res1 = self._post("/api/settings", patch1)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["settings_version"], v0 + 1)
            self.assertEqual(res1["settings_epoch"], epoch)
            for k, val in patch1.items():
                self.assertEqual(res1["settings"][k], val, f"Mismatch on saved field {k}")

            # Exactly ONE settings.updated SSE event must be emitted for the entire 6-field save
            emitted: list[dict[str, Any]] = []
            while True:
                try:
                    ev = ev_q.get_nowait()
                    if ev and ev.get("kind") == "settings.updated":
                        emitted.append(ev)
                except queue_mod.Empty:
                    break
            self.assertEqual(len(emitted), 1, f"Expected 1 atomic settings.updated event, got {len(emitted)}: {emitted}")
            payload = emitted[0]["payload"]
            self.assertEqual(set(payload["keys"]), set(patch1.keys()))
            self.assertEqual(payload["settings_version"], v0 + 1)
            self.assertEqual(payload["settings_epoch"], epoch)
            for k, val in patch1.items():
                self.assertEqual(payload["settings"][k], val)

            # GET /api/settings and GET /api/bootstrap immediately agree with all 6 saved values
            got_settings = self._get("/api/settings")
            self.assertEqual(got_settings["settings_version"], v0 + 1)
            self.assertEqual(got_settings["settings_epoch"], epoch)
            for k, val in patch1.items():
                self.assertEqual(got_settings["settings"][k], val)

            boot1 = self._get("/api/bootstrap")
            self.assertEqual(boot1["settings_version"], v0 + 1)
            for k, val in patch1.items():
                self.assertEqual(boot1["settings"][k], val)

            # Race test: GET /api/bootstrap blocked in backends.all_statuses() while POST /api/settings commits patch2
            # must return patch2 (because /api/bootstrap reads SQLite AFTER backend probes finish).
            entered_probe = threading.Event()
            release_probe = threading.Event()
            orig_all_statuses = self.backends.all_statuses

            def _slow_all_statuses(*, force_refresh: bool = False) -> list[dict[str, Any]]:
                entered_probe.set()
                release_probe.wait(timeout=5.0)
                return orig_all_statuses(force_refresh=force_refresh)

            boot_result: dict[str, Any] = {}
            boot_error: list[BaseException] = []

            def _fetch_boot() -> None:
                try:
                    boot_result.update(self._get("/api/bootstrap"))
                except BaseException as exc:
                    boot_error.append(exc)

            patch2 = {
                "default_backend": "codex",
                "default_model": "gpt-5.4",
                "default_effort": "xhigh",
                "max_parallel_tasks": 12,
                "auto_clarify": True,
                "auto_decompose": False,
            }
            with mock.patch.object(self.backends, "all_statuses", side_effect=_slow_all_statuses):
                t_boot = threading.Thread(target=_fetch_boot, daemon=True)
                t_boot.start()
                self.assertTrue(entered_probe.wait(timeout=3.0), "bootstrap did not enter backend probe")
                res2 = self._post("/api/settings", patch2)
                self.assertEqual(res2["settings_version"], v0 + 2)
                release_probe.set()
                t_boot.join(timeout=5.0)

            self.assertFalse(boot_error, f"bootstrap failed: {boot_error}")
            self.assertEqual(boot_result["settings_version"], v0 + 2)
            for k, val in patch2.items():
                self.assertEqual(boot_result["settings"][k], val, f"Stale bootstrap field {k}")

            # Atomic validation: invalid patches return HTTP 400 and leave ALL persisted fields untouched
            bad_patches: list[dict[str, Any]] = [
                {"default_backend": "agy", "max_parallel_tasks": 99},
                {"default_backend": "agy", "max_parallel_tasks": True},
                {"default_backend": "agy", "max_parallel_tasks": 0},
                {"default_backend": "", "default_effort": "low"},
                {"default_effort": "bogus", "auto_clarify": False},
                {"auto_clarify": "yes"},
                {"auto_decompose": 1},
                {"default_model": 42},
            ]
            for bad in bad_patches:
                req = urllib.request.Request(
                    f"{self.base}/api/settings",
                    data=json.dumps(bad).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 400, f"Expected 400 for bad settings patch {bad!r}")

            after_bad = self._get("/api/settings")
            self.assertEqual(after_bad["settings_version"], v0 + 2)
            for k, val in patch2.items():
                self.assertEqual(after_bad["settings"][k], val, f"Invalid patch mutated {k}")
        finally:
            self.db.unsubscribe(ev_q)

        # Built UI bundle ships Global Defaults feedback & sync markers
        assets_dir = self.static_dir / "assets"
        js_files = list(assets_dir.glob("*.js")) if assets_dir.is_dir() else []
        self.assertTrue(js_files, f"Expected built JS bundle under {assets_dir}")
        js_bundle = "\n".join(p.read_text(encoding="utf-8") for p in js_files)
        for token in ("data-settings-saved", "Defaults saved", "Unsaved changes"):
            self.assertIn(token, js_bundle, f"Expected settings UI marker {token!r} in built JS bundle")

        # Run real TypeScript settings & stream sync unit tests when Node >= 22 is available
        node_bin = shutil.which("node")
        if node_bin:
            ver = subprocess.run([node_bin, "-p", "process.versions.node.split('.')[0]"], capture_output=True, text=True)
            if ver.returncode == 0 and int(ver.stdout.strip() or "0") >= 22:
                web_dir = self.static_dir.parent
                res = subprocess.run(
                    [node_bin, "--test", "tests/settingsHelpers.test.mjs", "tests/streamHelpers.test.mjs"],
                    cwd=str(web_dir),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, f"settings web tests failed:\n{res.stdout}\n{res.stderr}")

    def test_workbench_source_files_stay_under_b17_line_budget(self) -> None:
        """All non-test Workbench server and web source files stay under B17's 1,500-line ceiling."""
        wb_root = Path(__file__).resolve().parents[1]
        sources = list((wb_root / "server").glob("*.py")) + list((wb_root / "web" / "src").rglob("*.ts")) + list(
            (wb_root / "web" / "src").rglob("*.tsx")
        )
        self.assertGreater(len(sources), 15)
        oversized = [
            f"{p.relative_to(wb_root)} ({len(p.read_text(encoding='utf-8').splitlines())} lines)"
            for p in sorted(sources)
            if len(p.read_text(encoding="utf-8").splitlines()) > 1500
        ]
        self.assertEqual(oversized, [], f"Workbench source files exceeding B17 (1,500 lines): {oversized}")

if __name__ == "__main__":
    unittest.main()
