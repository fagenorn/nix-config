"""Detached release-execution helper script and pure release utility functions."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import git_ops


def terminate_release_process(proc: subprocess.Popen[Any] | None, pid: str, res_dir: Path) -> None:
    """Terminate any wedged detached release process group cleanly."""
    pids_to_kill: list[int] = []
    if proc is not None and proc.poll() is None:
        pids_to_kill.append(proc.pid)
    pid_file = res_dir / f"{pid}.pid"
    if pid_file.is_file():
        try:
            raw_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if raw_pid > 1 and raw_pid != os.getpid() and raw_pid not in pids_to_kill:
                pids_to_kill.append(raw_pid)
        except Exception:
            pass
        pid_file.unlink(missing_ok=True)
    for target_pid in pids_to_kill:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(target_pid, sig)
            except ProcessLookupError:
                break
            except Exception:
                try:
                    os.kill(target_pid, sig)
                except Exception:
                    break
            if sig == signal.SIGTERM:
                time.sleep(0.1)
    if proc is not None:
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass


def fetch_prioritized_failure_logs(repo: Path, failed: list[dict[str, str]]) -> str:
    """Fetch failed run logs from up to 2 distinct root-cause checks (concrete jobs first)."""
    prioritized = git_ops.prioritize_failed_checks(failed)
    seen_runs: set[str] = set()
    parts: list[str] = []
    for chk in prioritized:
        run_id = (chk.get("run_id") or "").strip()
        if not run_id or run_id in seen_runs:
            continue
        seen_runs.add(run_id)
        log_txt = git_ops.fetch_failed_run_logs(repo, run_id)
        if log_txt:
            parts.append(f"### Check `{chk['name']}` (run {run_id})\n{log_txt}")
        if len(seen_runs) >= 2:
            break
    return "\n\n".join(parts)


def format_branch_release_detail(
    info: dict[str, Any],
    *,
    rel_branch: str,
    fallback: str = "",
) -> str:
    """Format a concise human-readable status line for a branch-promotion release PR."""
    pending = info.get("checks_pending") or []
    passed = info.get("checks_passed") or []
    failed = info.get("checks_failed") or []
    merge_state = info.get("merge_state", "UNKNOWN")

    if pending:
        return f"Running checks ({len(pending)} remaining)"
    if failed:
        names = ", ".join(f["name"] for f in failed[:2])
        return f"Checks failed: {names}"
    if merge_state == "BEHIND":
        return f"Syncing branch with {rel_branch}…"
    if merge_state == "DIRTY":
        return f"Merge conflict with {rel_branch}"
    if info.get("is_draft"):
        return "Release PR is a draft"
    if merge_state in ("CLEAN", "HAS_HOOKS"):
        return "Merging to production…"
    if not passed:
        return fallback or "Waiting for checks to start…"
    if merge_state == "BLOCKED":
        return "Waiting on branch protection…"
    return fallback or "Checking release status…"


_DETACHED_RELEASE_HELPER = r"""
import contextlib
import datetime
import fcntl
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

def _resolve_repo_lock_file(repo_dir: Path):
    try:
        resolved = repo_dir.resolve()
    except OSError:
        return None
    dot_git = resolved / ".git"
    if dot_git.is_dir():
        return dot_git / "wb-repo.lock"
    if dot_git.is_file():
        try:
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:"):
                gdir = Path(raw.split(":", 1)[1].strip())
                if not gdir.is_absolute():
                    gdir = (resolved / gdir).resolve()
                commondir_file = gdir / "commondir"
                if commondir_file.is_file():
                    rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                    cdir = (gdir / rel).resolve()
                    if cdir.is_dir():
                        return cdir / "wb-repo.lock"
                if gdir.is_dir():
                    return gdir / "wb-repo.lock"
        except OSError:
            pass
    if (resolved / "HEAD").is_file() and (resolved / "objects").is_dir():
        return resolved / "wb-repo.lock"
    return None

@contextlib.contextmanager
def _repo_lock(repo_dir: Path):
    lock_file = _resolve_repo_lock_file(repo_dir)
    if lock_file is None:
        yield
        return
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_file, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass

head_sha = ""
try:
    result_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    print(f"[{_utcnow()}] Starting detached release in {repo}: {deploy_cmd}", flush=True)
    with _repo_lock(repo):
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
            if cur_br != def_branch:
                dirty = subprocess.run(
                    ["git", "-C", str(repo), "status", "--porcelain"],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                if dirty:
                    br_label = f"branch '{cur_br}'" if cur_br else "detached HEAD"
                    raise RuntimeError(f"Cannot switch from dirty {br_label} to '{def_branch}' before release")
                co_r = subprocess.run(
                    ["git", "-C", str(repo), "checkout", def_branch],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if co_r.returncode != 0:
                    raise RuntimeError(f"git checkout {def_branch} failed: {(co_r.stderr or co_r.stdout).strip()}")
            try:
                p_rc = subprocess.run(
                    ["git", "-C", str(repo), "pull", "--rebase", "--autostash", "origin", def_branch],
                    text=True,
                    timeout=120,
                ).returncode
            except subprocess.TimeoutExpired:
                subprocess.run(
                    ["git", "-C", str(repo), "rebase", "--abort"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
                raise RuntimeError(f"git pull --rebase --autostash origin {def_branch} timed out after 120s")
            if p_rc != 0:
                subprocess.run(
                    ["git", "-C", str(repo), "rebase", "--abort"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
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
