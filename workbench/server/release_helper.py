"""Detached release-execution helper script (survives host/daemon restarts)."""

from __future__ import annotations

_DETACHED_RELEASE_HELPER = r"""
import datetime
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

repo_str, def_branch, deploy_cmd, result_path_str, log_path_str = sys.argv[1:6]
cmd_timeout_s = max(5, int(sys.argv[6])) if len(sys.argv) > 6 and sys.argv[6].isdigit() else 1200
repo = Path(repo_str)
result_path = Path(result_path_str)
log_path = Path(log_path_str)
pid_path = result_path.with_suffix(".pid")

def _utcnow() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

def _write_result(ok: bool, commit: str, error: str) -> None:
    result_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = result_path.with_name(result_path.name + ".tmp")
    payload = {
        "ok": bool(ok),
        "commit": commit,
        "finished_at": _utcnow(),
        "error": "" if ok else error,
    }
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(result_path))

def _tail_log(limit: int = 4000) -> str:
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        txt = log_path.read_text(encoding="utf-8", errors="replace")
        return txt[-limit:].strip()
    except Exception:
        return ""

head_sha = ""
try:
    result_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    print(f"[{_utcnow()}] Starting detached release in {repo}: {deploy_cmd}", flush=True)
    has_origin = subprocess.run(
        ["git", "-C", str(repo), "remote", "get-url", "origin"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    if has_origin:
        print(f"[{_utcnow()}] Updating checkout from origin/{def_branch}...", flush=True)
        f_rc = subprocess.run(["git", "-C", str(repo), "fetch", "origin", def_branch], text=True, timeout=60).returncode
        if f_rc != 0:
            raise RuntimeError(f"git fetch origin {def_branch} failed with exit code {f_rc}")
        cur_br = subprocess.run(
            ["git", "-C", str(repo), "branch", "--show-current"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        if cur_br and cur_br != def_branch:
            dirty = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True,
                text=True,
            ).stdout.strip()
            if not dirty:
                subprocess.run(["git", "-C", str(repo), "checkout", def_branch], text=True, timeout=30)
        p_rc = subprocess.run(
            ["git", "-C", str(repo), "pull", "--rebase", "--autostash", "origin", def_branch],
            text=True,
            timeout=120,
        ).returncode
        if p_rc != 0:
            raise RuntimeError(f"git pull --rebase --autostash origin {def_branch} failed with exit code {p_rc}")

    hr = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    if hr.returncode == 0:
        head_sha = hr.stdout.strip()

    print(f"[{_utcnow()}] Executing deploy command at {head_sha[:12]} (timeout {cmd_timeout_s}s): {deploy_cmd}", flush=True)
    proc = subprocess.Popen(["/bin/sh", "-lc", deploy_cmd], cwd=str(repo), start_new_session=True)
    try:
        rc = proc.wait(timeout=cmd_timeout_s)
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except Exception:
                try:
                    proc.terminate() if sig == signal.SIGTERM else proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=3)
                break
            except Exception:
                pass
        msg = f"Deploy command timed out after {cmd_timeout_s}s"
        print(f"[{_utcnow()}] {msg}", flush=True)
        tail = _tail_log()
        _write_result(False, head_sha, ((tail + "\n" + msg).strip() if tail else msg)[-4000:])
        sys.exit(124)
    if rc != 0:
        print(f"[{_utcnow()}] Deploy command failed with exit code {rc}", flush=True)
        _write_result(False, head_sha, _tail_log() or f"Command exited with code {rc}")
        sys.exit(rc)

    hr2 = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    if hr2.returncode == 0 and hr2.stdout.strip():
        head_sha = hr2.stdout.strip()

    print(f"[{_utcnow()}] Release succeeded at {head_sha[:12]}", flush=True)
    _write_result(True, head_sha, "")
except Exception as exc:
    print(f"[{_utcnow()}] Release error: {exc}", flush=True)
    tail = _tail_log()
    err_msg = tail if tail else str(exc)
    if str(exc) not in err_msg:
        err_msg = (err_msg + "\n" + str(exc)).strip()
    _write_result(False, head_sha, err_msg[-4000:])
    sys.exit(1)
finally:
    try:
        pid_path.unlink(missing_ok=True)
    except Exception:
        pass
"""
