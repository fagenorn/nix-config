"""Focused behavioral tests for Workbench watchdog, error classification, effort downgrade, stdin, and recovery."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from workbench.server.backends import (
    AgentBackend,
    AgyBackend,
    BackendRegistry,
    ClaudeBackend,
    CodexBackend,
    TokenUsage,
    TurnResult,
    _clean_env,
    _parse_ps_time,
    _spawn_and_stream,
)
from workbench.server.db import Database
from workbench.server.git_ops import ensure_worktree
from workbench.server.projects import onboard_local_project
from workbench.server.prompts import (
    SUMMARY_SCHEMA,
    _build_execute_prompt,
    _extract_raw_summary_block,
    _format_friendly_ask_error,
    _format_friendly_conflict_error,
    _format_friendly_execution_error,
    _is_clean_layman_summary,
    _is_transient_backend_error,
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


class WorkbenchReliabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-rel-"))
        self.data_dir = self.tmp / "data"
        self.db = Database(self.data_dir / "workbench.db")
        self.backends = BackendRegistry()
        self.runner = TaskRunner(self.db, self.backends, self.data_dir, ci_poll_interval=60.0)
        self.runner._recovery_backoff_seconds = 0.02

    def tearDown(self) -> None:
        self.runner.shutdown()
        self.db.close()

    def _wait_status(self, task_id: str, wanted: set[str], timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = self.db.get_task(task_id)
            if t and t["status"] in wanted:
                return t
            time.sleep(0.05)
        raise AssertionError(f"Task {task_id} did not reach {wanted}; last={self.db.get_task(task_id)}")

    # ------------------------------------------------------------------
    # 1. Watchdog error preservation (do not mask with INTERRUPTED)
    # ------------------------------------------------------------------

    def test_agy_and_claude_preserve_timeout_and_stall_over_sigterm_interrupted_json(self) -> None:
        """Graceful SIGTERM JSON status=INTERRUPTED must never overwrite local timeout or stall errors."""
        fake_agy = self.tmp / "fake_agy_sigterm.py"
        fake_agy.write_text(
            "#!/usr/bin/env python3\n"
            "import json, signal, sys, time\n"
            "_ = sys.stdin.read()\n"
            "def _on_term(_signum, _frame):\n"
            "    print(json.dumps({'event':'result','result':{'conversation_id':'agy-wd-1','status':'INTERRUPTED','usage':{'input_tokens':77,'output_tokens':12}}}), flush=True)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, _on_term)\n"
            "print(json.dumps({'event':'init','conversation_id':'agy-wd-1'}), flush=True)\n"
            "time.sleep(30)\n"
        )
        fake_agy.chmod(0o755)
        agy = AgyBackend()
        agy.binary = lambda: str(fake_agy)  # type: ignore[method-assign]

        # Wall-clock timeout must be preserved, NOT overwritten with "agy status: INTERRUPTED"
        res_to = agy.run_turn(cwd=self.tmp, prompt="hang", timeout_seconds=1, idle_timeout_seconds=30)
        self.assertFalse(res_to.ok)
        self.assertEqual(res_to.exit_code, -9)
        self.assertIn("Timed out after 1s", res_to.error)
        self.assertNotIn("INTERRUPTED", res_to.error)
        self.assertEqual(res_to.usage.input_tokens, 77)

        # Stall kill must also be preserved over INTERRUPTED
        res_st = agy.run_turn(cwd=self.tmp, prompt="stall", timeout_seconds=30, idle_timeout_seconds=1)
        self.assertFalse(res_st.ok)
        self.assertEqual(res_st.exit_code, -9)
        self.assertIn("Stalled (no activity for", res_st.error)
        self.assertNotIn("INTERRUPTED", res_st.error)

        # Same guarantee for ClaudeBackend
        fake_claude = self.tmp / "fake_claude_sigterm.py"
        fake_claude.write_text(
            "#!/usr/bin/env python3\n"
            "import json, signal, sys, time\n"
            "_ = sys.stdin.read()\n"
            "def _on_term(_signum, _frame):\n"
            "    print(json.dumps({'type':'result','session_id':'cl-wd-1','is_error':True,'result':'Interrupted by signal','usage':{'input_tokens':55,'output_tokens':9}}), flush=True)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, _on_term)\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'cl-wd-1'}), flush=True)\n"
            "time.sleep(30)\n"
        )
        fake_claude.chmod(0o755)
        claude = ClaudeBackend()
        claude.binary = lambda: str(fake_claude)  # type: ignore[method-assign]

        res_cl = claude.run_turn(cwd=self.tmp, prompt="hang", timeout_seconds=1, idle_timeout_seconds=30)
        self.assertFalse(res_cl.ok)
        self.assertEqual(res_cl.exit_code, -9)
        self.assertIn("Timed out after 1s", res_cl.error)
        self.assertEqual(res_cl.usage.input_tokens, 55)

    # ------------------------------------------------------------------
    # 2. Process-tree-aware stall watchdog
    # ------------------------------------------------------------------

    def test_spawn_and_stream_process_tree_aware_stall_detection(self) -> None:
        """Active descendant tools extend past tool_idle_timeout up to active ceiling; sleeping children stall promptly."""
        self.assertAlmostEqual(_parse_ps_time("0:02.45"), 2.45, places=2)
        self.assertAlmostEqual(_parse_ps_time("1:02:03"), 3723.0, places=2)
        self.assertAlmostEqual(_parse_ps_time("2-00:01:05"), 172865.0, places=2)

        # Case A: Parent silent while a real CPU-busy child runs for 2.2s (> 1s tool_idle_timeout, < 8s active ceiling)
        active_parent = self.tmp / "active_tool_parent.py"
        active_parent.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; end=time.monotonic()+2.2; x=0\\nwhile time.monotonic()<end: x=(x+1)%997'])\n"
            "p.wait()\n"
            "print('CHILD_DONE', flush=True)\n"
        )
        active_parent.chmod(0o755)
        lines: list[str] = []
        rc, err, _dur = _spawn_and_stream(
            [sys.executable, str(active_parent)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=15,
            on_line=lines.append,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=1,
            active_tool_idle_timeout_seconds=8,
            is_tool_active=lambda: True,
            descendant_probe_interval=0.4,
        )
        self.assertEqual(rc, 0, f"Active descendant tool should not have been killed: {err}")
        self.assertIn("CHILD_DONE", lines)

        # Case B: Active descendant exceeding active_tool_idle_timeout_seconds ceiling IS terminated
        runaway_parent = self.tmp / "runaway_tool_parent.py"
        runaway_parent.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; end=time.monotonic()+30; x=0\\nwhile time.monotonic()<end: x=(x+1)%997'])\n"
            "p.wait()\n"
        )
        runaway_parent.chmod(0o755)
        rc2, err2, dur2 = _spawn_and_stream(
            [sys.executable, str(runaway_parent)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=20,
            on_line=lambda _l: None,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=1,
            active_tool_idle_timeout_seconds=2,
            is_tool_active=lambda: True,
            descendant_probe_interval=0.4,
        )
        self.assertEqual(rc2, -9)
        self.assertIn("Stalled", err2)
        self.assertLess(dur2, 6.0)

        # Case C: Purely sleeping/deadlocked child (zero CPU progress) is killed well before the 15s active ceiling
        sleeping_parent = self.tmp / "sleeping_tool_parent.py"
        sleeping_parent.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "p.wait()\n"
        )
        sleeping_parent.chmod(0o755)
        rc3, err3, dur3 = _spawn_and_stream(
            [sys.executable, str(sleeping_parent)],
            cwd=self.tmp,
            env=_clean_env(),
            timeout_seconds=20,
            on_line=lambda _l: None,
            idle_timeout_seconds=1,
            tool_idle_timeout_seconds=1,
            active_tool_idle_timeout_seconds=15,
            is_tool_active=lambda: True,
            descendant_probe_interval=0.5,
        )
        self.assertEqual(rc3, -9)
        self.assertIn("Stalled", err3)
        self.assertLess(dur3, 6.0)

    # ------------------------------------------------------------------
    # 3. AgyBackend -high effort-drop bug fix
    # ------------------------------------------------------------------

    def test_agy_effort_downgrade_rewrites_high_and_xhigh_models(self) -> None:
        """Requesting low/medium effort downgrades -high/-xhigh models without ever upgrading lower-effort models."""
        agy = AgyBackend()
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-high", "low"), ("gemini-4-neon-low", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-high", "medium"), ("gemini-4-neon-medium", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-xhigh", "low"), ("gemini-4-neon-low", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-xhigh", "medium"), ("gemini-4-neon-medium", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-medium", "low"), ("gemini-4-neon-low", ""))
        # Never silently upgrade user's explicit lower-effort model when default_effort is high
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-medium", "high"), ("gemini-4-neon-medium", ""))
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-low", "high"), ("gemini-4-neon-low", ""))
        # Same effort -> no conflicting --effort flag
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon-high", "high"), ("gemini-4-neon-high", ""))
        # Unsuffixed model -> preserve --effort flag
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-neon", "low"), ("gemini-4-neon", "low"))
        self.assertEqual(agy._resolve_model_and_effort("", "low"), ("", "low"))

        # Cached model list without -low falls back cleanly to -medium
        agy._models_cache = (
            time.monotonic(),
            [
                {"id": "gemini-4-argon-high", "label": "Argon High"},
                {"id": "gemini-4-argon-medium", "label": "Argon Medium"},
            ],
        )
        self.assertEqual(agy._resolve_model_and_effort("gemini-4-argon-high", "low"), ("gemini-4-argon-medium", ""))

        # Verify actual CLI argv emitted by AgyBackend.run_turn
        argv_file = self.tmp / "agy_effort_argv.json"
        fake_agy = self.tmp / "fake_agy_effort.py"
        fake_agy.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            f"pathlib.Path({str(argv_file)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "_ = sys.stdin.read()\n"
            "print(json.dumps({'event':'result','result':{'conversation_id':'c-eff','status':'SUCCESS','response':'ok'}}), flush=True)\n"
        )
        fake_agy.chmod(0o755)
        agy._models_cache = None
        agy.binary = lambda: str(fake_agy)  # type: ignore[method-assign]
        res = agy.run_turn(cwd=self.tmp, prompt="triage", model="gemini-4-neon-high", effort="low")
        self.assertTrue(res.ok)
        argv = json.loads(argv_file.read_text())
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-low")
        self.assertNotIn("--effort", argv)

    # ------------------------------------------------------------------
    # 4. Threaded stdin prompts (>64KB, zero argv exposure) & API key isolation
    # ------------------------------------------------------------------

    def test_all_backends_pass_large_prompts_via_stdin_never_argv(self) -> None:
        """agy, claude, and codex pass >128KB prompts via threaded stdin with zero prompt text in argv."""
        large_prompt = "SECRET_PROMPT_MARKER " + ("x" * 131_072) + " END_MARKER"

        # 1. AgyBackend (stream-json stdin)
        agy_cap = self.tmp / "agy_cap.json"
        fake_agy = self.tmp / "fake_agy_stdin.py"
        fake_agy.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "raw = sys.stdin.read()\n"
            f"pathlib.Path({str(agy_cap)!r}).write_text(json.dumps({{'argv': sys.argv[1:], 'stdin': raw}}))\n"
            "print(json.dumps({'event':'result','result':{'conversation_id':'c-in','status':'SUCCESS','response':'ok'}}), flush=True)\n"
        )
        fake_agy.chmod(0o755)
        agy = AgyBackend()
        agy.binary = lambda: str(fake_agy)  # type: ignore[method-assign]
        res_a = agy.run_turn(cwd=self.tmp, prompt=large_prompt, timeout_seconds=10)
        self.assertTrue(res_a.ok, res_a.error)
        cap_a = json.loads(agy_cap.read_text())
        self.assertIn("--input-format", cap_a["argv"])
        self.assertNotIn("-p", cap_a["argv"])
        self.assertFalse(any("SECRET_PROMPT_MARKER" in a for a in cap_a["argv"]))
        msg_obj = json.loads(cap_a["stdin"].strip())
        self.assertEqual(msg_obj["event"], "user")
        self.assertEqual(msg_obj["message"]["content"], large_prompt)

        # 2. ClaudeBackend
        cl_cap = self.tmp / "cl_cap.json"
        fake_cl = self.tmp / "fake_cl_stdin.py"
        fake_cl.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "raw = sys.stdin.read()\n"
            f"pathlib.Path({str(cl_cap)!r}).write_text(json.dumps({{'argv': sys.argv[1:], 'stdin': raw}}))\n"
            "print(json.dumps({'type':'result','session_id':'cl-in','result':'ok','is_error':False}), flush=True)\n"
        )
        fake_cl.chmod(0o755)
        cl = ClaudeBackend()
        cl.binary = lambda: str(fake_cl)  # type: ignore[method-assign]
        res_c = cl.run_turn(cwd=self.tmp, prompt=large_prompt, timeout_seconds=10)
        self.assertTrue(res_c.ok, res_c.error)
        cap_c = json.loads(cl_cap.read_text())
        self.assertIn("-p", cap_c["argv"])
        self.assertFalse(any("SECRET_PROMPT_MARKER" in a for a in cap_c["argv"]))
        self.assertEqual(cap_c["stdin"], large_prompt)

        # 3. CodexBackend (initial and resume)
        cx_cap = self.tmp / "cx_cap.json"
        fake_cx = self.tmp / "fake_cx_stdin.py"
        fake_cx.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "raw = sys.stdin.read()\n"
            f"pathlib.Path({str(cx_cap)!r}).write_text(json.dumps({{'argv': sys.argv[1:], 'stdin': raw}}))\n"
            "print(json.dumps({'type':'thread.started','thread_id':'cx-in'}), flush=True)\n"
            "print(json.dumps({'type':'item.completed','item':{'id':'m1','type':'agent_message','text':'ok'}}), flush=True)\n"
            "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':1,'output_tokens':1}}), flush=True)\n"
        )
        fake_cx.chmod(0o755)
        cx = CodexBackend()
        cx.binary = lambda: str(fake_cx)  # type: ignore[method-assign]
        for sid in ("", "cx-in"):
            res_x = cx.run_turn(cwd=self.tmp, prompt=large_prompt, session_id=sid, timeout_seconds=10)
            self.assertTrue(res_x.ok, res_x.error)
            cap_x = json.loads(cx_cap.read_text())
            self.assertEqual(cap_x["argv"][-1], "-")
            self.assertFalse(any("SECRET_PROMPT_MARKER" in a for a in cap_x["argv"]))
            self.assertEqual(cap_x["stdin"], large_prompt)

    def test_agy_configure_api_key_does_not_pollute_global_os_environ(self) -> None:
        """configure_api_key must scope GEMINI_API_KEY strictly to AgyBackend subprocesses, never os.environ."""
        prev_env = os.environ.pop("GEMINI_API_KEY", None)
        try:
            agy = AgyBackend()
            settings_file = self.tmp / "agy-settings.json"
            agy._settings_path = lambda: settings_file  # type: ignore[method-assign]

            agy.configure_api_key("test-only-key-xyz")
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            self.assertNotIn("GEMINI_API_KEY", _clean_env())
            self.assertEqual(agy._env().get("GEMINI_API_KEY"), "test-only-key-xyz")
            self.assertEqual(json.loads(settings_file.read_text()).get("modelProvider"), "gemini")

            agy.configure_api_key("")
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            self.assertNotIn("GEMINI_API_KEY", agy._env())
            self.assertNotIn("modelProvider", json.loads(settings_file.read_text()))
        finally:
            if prev_env is not None:
                os.environ["GEMINI_API_KEY"] = prev_env

    # ------------------------------------------------------------------
    # 5. Triage session isolation, timeout degradation, Stage 2 3600s cap
    # ------------------------------------------------------------------

    def test_triage_does_not_leak_session_and_degrades_cleanly_on_timeout(self) -> None:
        """Stage 1 triage uses save_session=False, degrades cleanly on timeout into Stage 2 (3600s cap), and fails fast on auth errors."""
        repo = _init_repo(self.tmp / "triage-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="triage-demo", verify_cmd="", ship_mode="manual")

        calls: list[dict[str, Any]] = []

        class TriageCheckBackend(AgentBackend):
            id = "agy"
            label = "Triage Check Fake"

            def __init__(self, mode: str) -> None:
                self.mode = mode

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
                **kwargs: Any,
            ) -> TurnResult:
                calls.append(
                    {
                        "cwd": str(cwd),
                        "session_id": session_id,
                        "read_only": read_only,
                        "timeout_seconds": timeout_seconds,
                        "schema_kind": (
                            "clarify"
                            if isinstance(json_schema, dict) and "clear" in (json_schema.get("properties") or {})
                            else "summary"
                            if json_schema is not None
                            else ""
                        ),
                    }
                )
                if isinstance(json_schema, dict) and "clear" in (json_schema.get("properties") or {}):
                    if on_event:
                        on_event({"type": "init", "session_id": "triage-plan-leaked-sid"})
                    if self.mode == "timeout":
                        return TurnResult(ok=False, session_id="triage-plan-leaked-sid", error="Timed out after 180s", exit_code=-9)
                    if self.mode == "auth":
                        return TurnResult(ok=False, error="verification required: sign in again", exit_code=1)
                    return TurnResult(
                        ok=True,
                        session_id="triage-plan-leaked-sid",
                        structured={"clear": True, "needs_plan_approval": False, "title": "Clean task", "plan_summary": "Do it", "scope": "single", "subtasks": [], "questions": []},
                    )
                if json_schema is not None:
                    return TurnResult(
                        ok=True,
                        structured={"headline": "Done", "what_changed": ["Updated file."], "why_it_matters": "Works.", "status_note": "Ready."},
                    )
                (cwd / "out.txt").write_text("ok\n")
                subprocess.run(["git", "-C", str(cwd), "add", "out.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Add out.txt", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="exec-wt-sid-1", text="Done.")

        # Case 1: Normal triage must NOT leak its session_id into Stage 2
        self.backends._map["agy"] = TriageCheckBackend("ok")
        t1 = self.db.create_task(project_id=proj["id"], prompt="Write out.txt")
        self.runner.enqueue(t1["id"])
        done1 = self._wait_status(t1["id"], {"ready"})
        self.assertEqual(done1["session_id"], "exec-wt-sid-1")
        exec_calls1 = [c for c in calls if not c["read_only"]]
        self.assertEqual(len(exec_calls1), 1)
        self.assertEqual(exec_calls1[0]["session_id"], "")
        self.assertEqual(exec_calls1[0]["timeout_seconds"], 3600)

        # Case 2: Triage timing out (after its retry) degrades cleanly into Stage 2 instead of failing
        calls.clear()
        self.backends._map["agy"] = TriageCheckBackend("timeout")
        t2 = self.db.create_task(project_id=proj["id"], prompt="Write out.txt even if triage times out")
        self.runner.enqueue(t2["id"])
        done2 = self._wait_status(t2["id"], {"ready"})
        self.assertEqual(done2["status"], "ready")
        triage_calls2 = [c for c in calls if c["schema_kind"] == "clarify"]
        exec_calls2 = [c for c in calls if not c["read_only"]]
        self.assertEqual(len(triage_calls2), 2)
        self.assertEqual(len(exec_calls2), 1)
        self.assertEqual(exec_calls2[0]["session_id"], "")
        sys_msgs2 = [m["content"] for m in self.db.list_messages(t2["id"]) if m["role"] == "system"]
        self.assertTrue(any("proceeding directly to implementation" in s for s in sys_msgs2), sys_msgs2)

        # Case 3: Auth/verification error in triage fails fast without retrying or running Stage 2
        calls.clear()
        self.backends._map["agy"] = TriageCheckBackend("auth")
        t3 = self.db.create_task(project_id=proj["id"], prompt="Blocked by auth")
        self.runner.enqueue(t3["id"])
        failed3 = self._wait_status(t3["id"], {"failed"})
        self.assertIn("sign-in", failed3["error"].lower())
        self.assertEqual(len(calls), 1, "Auth/verification errors must never auto-retry")

    # ------------------------------------------------------------------
    # 6. Transient-error, friendly-error, and Attempt-0 session fallback
    # ------------------------------------------------------------------

    def test_error_classification_and_attempt0_session_fallback(self) -> None:
        """Anchored HTTP patterns, auth precedence over timeout/interrupt, and immediate Attempt-0 stale session fallback."""
        # Non-transient false positives must return False
        for non_transient in (
            "verification required: complete captcha",
            "upstream handler failed",
            "downstream service rejected payload",
            "failed to parse stream-json output",
            "syntax error on line 429",
            "listening on port 502",
            "completed in 1503ms",
            "HTTP 401 Unauthorized",
        ):
            with self.subTest(non_transient=non_transient):
                self.assertFalse(_is_transient_backend_error(non_transient))

        # True transient errors must return True
        for transient in (
            "Stalled (no activity for 720s)",
            "Timed out after 3600s",
            "agy status: INTERRUPTED",
            "HTTP 429 Too Many Requests",
            "status code: 503",
            "502 Bad Gateway",
            "connection reset by peer",
            "stream closed unexpectedly",
        ):
            with self.subTest(transient=transient):
                self.assertTrue(_is_transient_backend_error(transient))

        # Auth errors take priority over timeout/interrupted across all three formatters
        auth_mixed = "verification required: request interrupted after timed out stream"
        for fn in (_format_friendly_execution_error, _format_friendly_ask_error, _format_friendly_conflict_error):
            msg = fn(auth_mixed)
            self.assertIn("sign-in", msg.lower())
            self.assertNotIn("interrupted", msg.lower())

        # Distinct messages for stall vs timeout vs network interrupt
        self.assertIn("stalled", _format_friendly_execution_error("Stalled (no activity for 720s)").lower())
        self.assertIn("time limit", _format_friendly_execution_error("Timed out after 3600s").lower())
        self.assertIn("interrupted", _format_friendly_execution_error("agy status: INTERRUPTED").lower())

        # Attempt 0 stale session_id falls back immediately to fresh session
        repo = _init_repo(self.tmp / "sess-fallback-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="sess-demo", verify_cmd="", ship_mode="manual")
        seen_sids: list[str] = []

        class StaleSessionBackend(AgentBackend):
            id = "agy"
            label = "Stale Session Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, session_id: str = "", json_schema=None, **kwargs: Any) -> TurnResult:
                if json_schema is not None:
                    return TurnResult(ok=True, structured={"headline": "Ok", "what_changed": ["Done."], "why_it_matters": "Ok.", "status_note": "Ok."})
                seen_sids.append(session_id)
                if session_id == "expired-conv-404":
                    return TurnResult(ok=False, error="conversation expired-conv-404 not found", exit_code=1)
                (cwd / "fixed.txt").write_text("recovered\n")
                subprocess.run(["git", "-C", str(cwd), "add", "fixed.txt"], check=True)
                subprocess.run(["git", "-C", str(cwd), "commit", "-m", "Recovered", "--no-gpg-sign"], check=True, capture_output=True)
                return TurnResult(ok=True, session_id="fresh-conv-2", text="Recovered cleanly.")

        self.backends._map["agy"] = StaleSessionBackend()
        task = self.db.create_task(project_id=proj["id"], prompt="Finish task")
        self.db.update_task(task["id"], {"session_id": "expired-conv-404"})
        self.runner.enqueue(task["id"], skip_clarify=True)
        done = self._wait_status(task["id"], {"ready"})
        self.assertEqual(seen_sids, ["expired-conv-404", ""])
        self.assertEqual(done["session_id"], "fresh-conv-2")

    # ------------------------------------------------------------------
    # 7. _TECH_JARGON_RE boundaries & execute prompt alignment
    # ------------------------------------------------------------------

    def test_jargon_regex_word_boundaries_and_execute_prompt_schema(self) -> None:
        """Plain English words like ahead/overhead/head and numeric IDs must not trigger jargon translation."""
        clean_summary = {
            "headline": "Moved ahead to reduce memory overhead and head off build delays for 1234567 records.",
            "what_changed": [
                "Improved processing speed for release 20261225 without any defaced labels.",
                "Kept background tasks moving smoothly.",
            ],
            "why_it_matters": "Teams get faster results with fewer interruptions.",
            "status_note": "All automated tests passed.",
        }
        self.assertTrue(_is_clean_layman_summary(clean_summary))

        for bad_headline in (
            "Reset HEAD to previous state.",
            "Landed commit c3cec93 cleanly.",
            "Cherry-picked 9282d2a404f2 onto branch.",
            "Updated worktree settings.",
            "Merged wb/fix-login into main.",
            "Reverted commit 1234567.",
        ):
            with self.subTest(bad_headline=bad_headline):
                self.assertFalse(_is_clean_layman_summary({"headline": bad_headline, "what_changed": ["Done."]}))

        repo = _init_repo(self.tmp / "prompt-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="prompt-demo", verify_cmd="just swarm-test", ship_mode="manual")
        task = self.db.create_task(project_id=proj["id"], prompt="Ship feature")
        prompt = _build_execute_prompt(proj, task, self.db)
        for key in SUMMARY_SCHEMA["required"]:
            self.assertIn(f'"{key}"', prompt)
        self.assertIn("busy-poll", prompt)
        self.assertIn("Stage 3 automatically runs `just swarm-test`", prompt)

        extracted = _extract_raw_summary_block(
            'Done!\n```summary\n{"headline":"Ready","what_changed":["Added check"],"why_it_matters":"Safer.","status_note":"Passed."}\n```'
        )
        self.assertIsNotNone(extracted)
        self.assertTrue(_is_clean_layman_summary(extracted))

    # ------------------------------------------------------------------
    # 8. _run_shell_step silent-hang watchdog & bounded output buffer
    # ------------------------------------------------------------------

    def test_run_shell_step_silent_hang_timeout_and_bounded_buffer(self) -> None:
        """_run_shell_step terminates silent commands at timeout and bounds buffered output to the tail."""
        repo = _init_repo(self.tmp / "shell-repo")
        proj = onboard_local_project(self.db, path=str(repo), name="shell-demo", verify_cmd="", ship_mode="manual")
        task = self.db.create_task(project_id=proj["id"], prompt="Shell test")

        # Silent command emitting zero newlines must still time out promptly
        t0 = time.monotonic()
        ok, out, rc = self.runner._run_shell_step(
            task["id"],
            proj["id"],
            repo,
            f"{sys.executable} -c 'import time; time.sleep(30)'",
            "verify",
            threading.Event(),
            {},
            timeout_seconds=1,
        )
        elapsed = time.monotonic() - t0
        self.assertFalse(ok)
        self.assertEqual(rc, -9)
        self.assertIn("timed out", out.lower())
        self.assertLess(elapsed, 5.0)

        # Noisy command emitting >200KB must be capped to max_output_chars while preserving the tail
        noisy_script = self.tmp / "noisy.py"
        noisy_script.write_text(
            "for i in range(4000):\n"
            "    print(f'LINE_{i:05d}_' + 'A' * 50)\n"
            "print('FINAL_TAIL_MARKER')\n"
        )
        ok2, out2, rc2 = self.runner._run_shell_step(
            task["id"],
            proj["id"],
            repo,
            f"{sys.executable} {noisy_script}",
            "verify",
            threading.Event(),
            {},
            timeout_seconds=15,
            max_output_chars=8192,
        )
        self.assertTrue(ok2)
        self.assertEqual(rc2, 0)
        self.assertLessEqual(len(out2), 8192)
        self.assertIn("FINAL_TAIL_MARKER", out2)
        self.assertNotIn("LINE_00000_", out2)

    # ------------------------------------------------------------------
    # 9. resume_interrupted gaps: verifying, planning, orphaned ask_threads
    # ------------------------------------------------------------------

    def test_resume_interrupted_handles_verifying_planning_and_orphaned_asks(self) -> None:
        """resume_interrupted routes verifying straight to verification, recovers planning tasks, and reconciles orphaned running asks."""
        repo = _init_repo(self.tmp / "resume-gaps-repo")
        proj = onboard_local_project(
            self.db,
            path=str(repo),
            name="resume-gaps",
            verify_cmd="grep -q 'VERIFIED_OK' deliverable.txt",
            ship_mode="auto_merge",
        )

        backend_calls: list[dict[str, Any]] = []

        class SpyBackend(AgentBackend):
            id = "agy"
            label = "Spy Fake"

            def binary(self) -> str | None:
                return "/usr/bin/true"

            def status(self) -> dict[str, Any]:
                return {"id": self.id, "label": self.label, "installed": True, "authenticated": True, "models": []}

            def list_models(self) -> list[dict[str, str]]:
                return []

            def run_turn(self, *, cwd: Path, prompt: str, json_schema=None, read_only: bool = False, **kwargs: Any) -> TurnResult:
                backend_calls.append({"cwd": str(cwd), "read_only": read_only, "has_schema": json_schema is not None, "prompt": prompt})
                if json_schema is not None and read_only:
                    return TurnResult(
                        ok=True,
                        structured={
                            "clear": True,
                            "needs_plan_approval": True,
                            "title": "Revised plan",
                            "plan_summary": "Updated plan after restart",
                            "plan": {"summary": "Updated plan.", "steps": [{"title": "Apply tweak", "detail": "Do it."}], "impact": "Better.", "risks": []},
                            "scope": "single",
                            "subtasks": [],
                            "questions": [],
                        },
                    )
                if json_schema is not None:
                    return TurnResult(ok=True, structured={"headline": "Shipped", "what_changed": ["Verified cleanly."], "why_it_matters": "Works.", "status_note": "Published."})
                return TurnResult(ok=True, text="Unexpected coding turn!")

        self.backends._map["agy"] = SpyBackend()

        # 1. Task interrupted in 'verifying' with a valid committed worktree -> must skip Stage 2 coding & ship cleanly
        t_ver = self.db.create_task(project_id=proj["id"], title="Interrupted verify", prompt="Ship verified file")
        wt_ver, br_ver, base_ver = ensure_worktree(
            repo=repo,
            worktrees_root=self.data_dir / "worktrees",
            project_id=proj["id"],
            task_id=t_ver["id"],
            title=t_ver["title"],
            default_branch="main",
        )
        (wt_ver / "deliverable.txt").write_text("VERIFIED_OK\n")
        subprocess.run(["git", "-C", str(wt_ver), "add", "deliverable.txt"], check=True)
        subprocess.run(["git", "-C", str(wt_ver), "commit", "-m", "Add deliverable", "--no-gpg-sign"], check=True, capture_output=True)
        self.db.update_task(
            t_ver["id"],
            {
                "status": "verifying",
                "worktree_path": str(wt_ver),
                "branch": br_ver,
                "base_commit": base_ver,
                "session_id": "conv-ver-1",
            },
        )

        # 2a. Task interrupted in 'planning' while revising a plan (has prior plan + user tweak message)
        t_plan_rev = self.db.create_task(project_id=proj["id"], title="Interrupted plan revision", prompt="Initial goal", mode="plan")
        self.db.update_task(t_plan_rev["id"], {"status": "planning", "plan_text": "Original plan"})
        self.db.add_message(t_plan_rev["id"], "user", "Also include dark mode", project_id=proj["id"])

        # 2b. Task interrupted in 'planning' with prior plan and no extra tweak message -> restores awaiting_approval
        t_plan_wait = self.db.create_task(project_id=proj["id"], title="Interrupted plan wait", prompt="Plan goal", mode="plan")
        self.db.update_task(t_plan_wait["id"], {"status": "planning", "plan_text": "Ready plan"})

        # 3. Orphaned 'running' ask thread + completed 'done' ask thread
        ask_orphan = self.db.create_ask_thread(project_id=proj["id"], question="Why is CI slow?")
        ask_done = self.db.create_ask_thread(project_id=proj["id"], question="What stack is this?")
        self.db.update_ask_thread(ask_done["id"], {"status": "done", "error": ""})

        resumed = self.runner.resume_interrupted()
        self.assertIn(t_ver["id"], resumed)
        self.assertIn(t_plan_rev["id"], resumed)
        self.assertIn(t_plan_wait["id"], resumed)

        # Verify task shipped cleanly with ZERO Stage 2 coding turns
        ver_final = self._wait_status(t_ver["id"], {"shipped"})
        self.assertEqual(ver_final["status"], "shipped")
        self.assertTrue((repo / "deliverable.txt").is_file())
        coding_calls = [c for c in backend_calls if not c["read_only"] and not c["has_schema"]]
        self.assertEqual(coding_calls, [], f"Verifying recovery must not run a Stage 2 coding turn: {coding_calls}")

        # Plan revision completed cleanly and reached awaiting_approval with updated plan
        plan_rev_final = self._wait_status(t_plan_rev["id"], {"awaiting_approval"})
        self.assertIn("Updated plan", plan_rev_final["plan_text"])

        # Plan wait restored immediately to awaiting_approval
        plan_wait_final = self.db.get_task(t_plan_wait["id"])
        assert plan_wait_final is not None
        self.assertEqual(plan_wait_final["status"], "awaiting_approval")

        # Orphaned ask thread reconciled; completed ask thread untouched
        orphan_after = self.db.get_ask_thread(ask_orphan["id"], include_messages=False)
        done_after = self.db.get_ask_thread(ask_done["id"], include_messages=False)
        assert orphan_after is not None and done_after is not None
        self.assertEqual(orphan_after["status"], "error")
        self.assertIn("restart", orphan_after["error"].lower())
        self.assertEqual(done_after["status"], "done")


if __name__ == "__main__":
    unittest.main()
