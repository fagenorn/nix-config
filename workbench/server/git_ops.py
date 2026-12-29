"""Clean, fast local git & worktree operations — zero GitHub-as-database overhead."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any


_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\bAGE-SECRET-KEY-1[0-9A-Z]{20,}\b"), "[REDACTED_AGE_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]{0,31}://)([^/\s:@]+):([^/\s@]+)@"), r"\1\2:[REDACTED]@"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{25,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._-]{16,}"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9_.-])"
            r"(?=[A-Za-z0-9_.-]++(?: [A-Za-z0-9_-]++)?+\s*+[:=]\s*+['\"]?+[^\s'\",;]{6,})"
            r"([A-Za-z0-9_.-]*(?:api[_ -]?key|password|passwd|secret[A-Za-z0-9_-]*+(?: [A-Za-z0-9_-]++)?+|(?:access[_ -]?)?token))"
            r"\s*[:=]\s*['\"]?[^\s'\",;]{6,}['\"]?"
        ),
        r"\1=[REDACTED]",
    ),
]


def redact_secrets(text: str) -> str:
    """Strip API keys, tokens, and inline credentials before publishing to PRs or logs."""
    out = text or ""
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _gh_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("GITHUB_TOKEN", None)
    env.pop("GH_TOKEN", None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def is_branch_protected(repo_slug: str, branch: str) -> bool:
    """Return True if GitHub branch protection requires checks/reviews on `branch`."""
    if not repo_slug or not branch:
        return False
    gh = shutil.which("gh")
    if not gh:
        return False
    try:
        r = subprocess.run(
            [gh, "api", f"repos/{repo_slug}/branches/{branch}/protection"],
            capture_output=True,
            text=True,
            env=_gh_env(),
            timeout=10,
        )
        if r.returncode != 0:
            return False
        data = json.loads(r.stdout or "{}")
        return bool(
            data.get("required_status_checks")
            or data.get("required_pull_request_reviews")
            or (data.get("enforce_admins") or {}).get("enabled")
        )
    except Exception:
        return False


def _git(repo: Path, *args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=check,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        if check:
            raise
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        note = f"git {' '.join(args)} timed out after {timeout}s"
        err = f"{err}\n{note}".strip() if err else note
        return subprocess.CompletedProcess(["git", "-C", str(repo), *args], 124, stdout=out, stderr=err)
    except OSError as exc:
        if check:
            raise
        return subprocess.CompletedProcess(["git", "-C", str(repo), *args], 127, stdout="", stderr=str(exc))


def is_worktree_clean(wt_dir: Path) -> bool:
    if not wt_dir.is_dir():
        return False
    r = _git(wt_dir, "status", "--porcelain", check=False, timeout=30)
    return r.returncode == 0 and not r.stdout.strip()


def get_head_tree_sha(wt_dir: Path) -> str:
    if not wt_dir.is_dir():
        return ""
    r = _git(wt_dir, "rev-parse", "--verify", "HEAD^{tree}", check=False, timeout=15)
    return r.stdout.strip() if r.returncode == 0 else ""


def snapshot_worktree_tree_sha(wt_dir: Path) -> str:
    """Compute the exact git tree SHA of `wt_dir` (including uncommitted changes) without mutating `.git/index`."""
    if not wt_dir.is_dir():
        return ""
    if is_worktree_clean(wt_dir):
        return get_head_tree_sha(wt_dir)
    try:
        with tempfile.TemporaryDirectory(prefix="wb-idx-") as tmpd:
            tmp_idx = Path(tmpd) / "index"
            env = dict(os.environ)
            env["GIT_TERMINAL_PROMPT"] = "0"
            env["GIT_INDEX_FILE"] = str(tmp_idx)
            r_read = subprocess.run(
                ["git", "-C", str(wt_dir), "read-tree", "HEAD"],
                capture_output=True,
                text=True,
                timeout=15,
                env=env,
            )
            if r_read.returncode != 0:
                return ""
            r_add = subprocess.run(
                ["git", "-C", str(wt_dir), "add", "-A"],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
            if r_add.returncode != 0:
                return ""
            r_tree = subprocess.run(
                ["git", "-C", str(wt_dir), "write-tree"],
                capture_output=True,
                text=True,
                timeout=15,
                env=env,
            )
            return r_tree.stdout.strip() if r_tree.returncode == 0 else ""
    except Exception:
        return ""


_SHARED_BUILD_CONFIG_BASENAMES: tuple[str, ...] = (
    "devenv.*",
    "Directory.*",
    "*.slnx",
    "*.csproj",
    "package.json",
    "pnpm-lock.yaml",
    "flake.*",
)


def is_shared_build_config_path(rel_path: str) -> bool:
    """Return True if `rel_path` is a shared build/root config file where cross-branch interaction requires re-verification."""
    norm = (rel_path or "").replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if not norm:
        return False
    if norm.startswith(".github/") or "/.github/" in norm:
        return True
    base = norm.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(base, pat) for pat in _SHARED_BUILD_CONFIG_BASENAMES)


def can_skip_post_rebase_verify(
    *,
    had_conflicts: bool,
    merge_base_known: bool,
    branch_files: list[str],
    upstream_files: list[str],
) -> tuple[bool, str]:
    """Return `(True, reason)` iff a clean rebase touched strictly disjoint non-config files."""
    if had_conflicts:
        return False, "conflicts"
    if not merge_base_known:
        return False, "unknown_base"
    b_set = {f.strip() for f in branch_files if f and f.strip()}
    u_set = {f.strip() for f in upstream_files if f and f.strip()}
    if b_set & u_set:
        return False, "overlapping_files"
    if any(is_shared_build_config_path(f) for f in (b_set | u_set)):
        return False, "shared_build_config"
    return True, "disjoint"


def slugify(text: str, max_len: int = 36) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (s[:max_len].strip("-") or "task")


def detect_default_branch(repo: Path, *, timeout: int = 10) -> str:
    cur = _git(repo, "branch", "--show-current", check=False, timeout=timeout).stdout.strip()
    if cur in ("dev", "main", "master"):
        return cur
    try:
        r = _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", check=False, timeout=timeout)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip().rsplit("/", 1)[-1]
    except Exception:
        pass
    for cand in ("main", "dev", "master"):
        r = _git(repo, "rev-parse", "--verify", f"refs/heads/{cand}", check=False, timeout=timeout)
        if r.returncode == 0:
            return cand
    return cur or "main"


def detect_repo_slug(repo: Path, *, timeout: int = 10) -> str:
    r = _git(repo, "remote", "get-url", "origin", check=False, timeout=timeout)
    url = r.stdout.strip()
    if not url:
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def ensure_worktree(
    *,
    repo: Path,
    worktrees_root: Path,
    project_id: str,
    task_id: str,
    title: str,
    default_branch: str,
) -> tuple[Path, str, str]:
    """Create (or reuse) an isolated worktree outside the repo so the main checkout stays spotless."""
    wt_dir = worktrees_root / project_id / task_id
    branch = f"wb/{task_id[-8:]}-{slugify(title)}"

    if wt_dir.is_dir() and (wt_dir / ".git").exists():
        cur_branch = _git(wt_dir, "branch", "--show-current", check=False).stdout.strip() or branch
        base = _git(repo, "rev-parse", default_branch, check=False).stdout.strip()
        return wt_dir, cur_branch, base

    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    # Best-effort fetch so new tasks start from latest remote default branch
    _git(repo, "fetch", "origin", default_branch, check=False, timeout=45)

    # Prefer origin/<default_branch> if it exists, else local <default_branch> or HEAD
    start_ref = default_branch
    for cand in (f"origin/{default_branch}", default_branch, "HEAD"):
        chk = _git(repo, "rev-parse", "--verify", cand, check=False)
        if chk.returncode == 0:
            start_ref = cand
            break

    base_commit = _git(repo, "rev-parse", start_ref).stdout.strip()
    _git(repo, "worktree", "prune", check=False)
    if wt_dir.exists():
        shutil.rmtree(wt_dir, ignore_errors=True)

    # Delete stale branch if reusing task_id
    _git(repo, "branch", "-D", branch, check=False)
    _git(repo, "worktree", "add", "-b", branch, str(wt_dir), base_commit)
    return wt_dir, branch, base_commit


def commit_wip_if_dirty(wt_dir: Path, message: str) -> str:
    """Ensure any uncommitted agent changes in the worktree are cleanly committed."""
    status = _git(wt_dir, "status", "--porcelain", check=False).stdout.strip()
    if status:
        _git(wt_dir, "add", "-A")
        _git(wt_dir, "commit", "-m", message, "--no-gpg-sign", check=False)
    return _git(wt_dir, "rev-parse", "HEAD", check=False).stdout.strip()


def get_diff_info(wt_dir: Path, base_commit: str) -> dict[str, Any]:
    """Return changed files, diffstat, commit log, and unified diff for the UI."""
    if not wt_dir.is_dir():
        return {
            "files": [],
            "stat": "",
            "diff": "",
            "commits": [],
            "commit_count": 0,
            "additions": 0,
            "deletions": 0,
        }
    ref = base_commit or "HEAD~1"
    # Check both committed vs base AND working-tree changes
    stat = _git(wt_dir, "diff", "--stat", ref, check=False).stdout.strip()
    numstat = _git(wt_dir, "diff", "--numstat", ref, check=False).stdout.splitlines()
    files = []
    seen_paths: set[str] = set()
    total_add = 0
    total_del = 0
    for line in numstat:
        parts = line.split("\t")
        if len(parts) == 3:
            a = int(parts[0]) if parts[0].isdigit() else 0
            d = int(parts[1]) if parts[1].isdigit() else 0
            total_add += a
            total_del += d
            files.append({"path": parts[2], "additions": a, "deletions": d})
            seen_paths.add(parts[2])

    # Include mode-only changes (e.g. `chmod +x`) or empty file additions omitted by `--numstat`
    name_only = _git(wt_dir, "diff", "--name-only", ref, check=False).stdout.splitlines()
    for raw_path in name_only:
        p = raw_path.strip()
        if p and p not in seen_paths:
            seen_paths.add(p)
            files.append({"path": p, "additions": 0, "deletions": 0})

    diff_raw = _git(wt_dir, "diff", ref, check=False).stdout
    truncated = len(diff_raw) > 250_000
    diff_text = diff_raw[:250_000] + ("\n... [diff truncated at 250 KB]" if truncated else "")

    log_raw = _git(wt_dir, "log", f"{ref}..HEAD", "--pretty=format:%h|%s|%an|%ar", check=False).stdout.splitlines()
    commits = []
    for line in log_raw:
        parts = line.split("|", 3)
        if len(parts) == 4:
            commits.append({"sha": parts[0], "subject": parts[1], "author": parts[2], "when": parts[3]})

    cnt_r = _git(wt_dir, "rev-list", "--count", f"{ref}..HEAD", check=False)
    try:
        commit_count = int(cnt_r.stdout.strip()) if cnt_r.returncode == 0 and cnt_r.stdout.strip() else len(commits)
    except ValueError:
        commit_count = len(commits)

    head = _git(wt_dir, "rev-parse", "HEAD", check=False).stdout.strip()
    return {
        "head": head,
        "base": base_commit,
        "files": files,
        "stat": stat,
        "diff": diff_text,
        "truncated": truncated,
        "commits": commits,
        "commit_count": commit_count,
        "additions": total_add,
        "deletions": total_del,
    }


def start_rebase_onto_target(
    *,
    repo: Path,
    wt_dir: Path,
    default_branch: str,
    title: str,
) -> dict[str, Any]:
    """Commit any dirty work and attempt a clean rebase onto latest default_branch.

    If conflicts occur, leaves the rebase in progress so the task's agent can
    resolve them cleanly, returning `conflicts: [paths...]`.
    Returns `rebased: True` whenever the branch actually moved onto a newer target commit
    (even when git rebase succeeded with zero text conflicts).
    """
    commit_wip_if_dirty(wt_dir, title)
    has_origin = _git(repo, "remote", "get-url", "origin", check=False).returncode == 0
    if has_origin:
        _git(repo, "fetch", "origin", default_branch, check=False, timeout=45)

    target_ref = (
        f"origin/{default_branch}"
        if (has_origin and _git(repo, "rev-parse", "--verify", f"origin/{default_branch}", check=False).returncode == 0)
        else default_branch
    )
    target_sha = _git(repo, "rev-parse", "--verify", target_ref, check=False).stdout.strip()
    head_before = _git(wt_dir, "rev-parse", "HEAD", check=False).stdout.strip()
    already_based = (
        _git(wt_dir, "merge-base", "--is-ancestor", target_ref, "HEAD", check=False).returncode == 0
    )
    mb_r = _git(wt_dir, "merge-base", "HEAD", target_ref, check=False)
    merge_base_before = mb_r.stdout.strip() if mb_r.returncode == 0 else ""
    merge_base_known = bool(merge_base_before)
    branch_files: list[str] = []
    upstream_files: list[str] = []
    if merge_base_known:
        branch_files = [
            ln.strip()
            for ln in _git(wt_dir, "diff", "--name-only", merge_base_before, "HEAD", check=False).stdout.splitlines()
            if ln.strip()
        ]
        upstream_files = [
            ln.strip()
            for ln in _git(wt_dir, "diff", "--name-only", merge_base_before, target_ref, check=False).stdout.splitlines()
            if ln.strip()
        ]

    rb = _git(wt_dir, "rebase", target_ref, check=False)
    if rb.returncode == 0:
        head_after = _git(wt_dir, "rev-parse", "HEAD", check=False).stdout.strip()
        rebased = (not already_based) or bool(head_before and head_after and head_before != head_after)
        return {
            "ok": True,
            "target_ref": target_ref,
            "target_sha": target_sha,
            "has_origin": has_origin,
            "conflicts": [],
            "rebased": rebased,
            "merge_base_known": merge_base_known,
            "branch_files": branch_files,
            "upstream_files": upstream_files,
        }

    conflicts = [
        ln.strip()
        for ln in _git(wt_dir, "diff", "--name-only", "--diff-filter=U", check=False).stdout.splitlines()
        if ln.strip()
    ]
    return {
        "ok": False,
        "target_ref": target_ref,
        "target_sha": target_sha,
        "has_origin": has_origin,
        "conflicts": conflicts,
        "rebased": True,
        "merge_base_known": merge_base_known,
        "branch_files": branch_files,
        "upstream_files": upstream_files,
        "error": (rb.stderr or rb.stdout).strip(),
    }


def _git_dir(wt_dir: Path) -> Path | None:
    if not wt_dir.is_dir():
        return None
    r = _git(wt_dir, "rev-parse", "--git-dir", check=False)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    gdir = Path(r.stdout.strip())
    if not gdir.is_absolute():
        gdir = (wt_dir / gdir).resolve()
    return gdir if gdir.is_dir() else None


def is_rebase_in_progress(wt_dir: Path) -> bool:
    gdir = _git_dir(wt_dir)
    if gdir is None:
        return False
    return (gdir / "rebase-merge").exists() or (gdir / "rebase-apply").exists()


def abort_rebase(wt_dir: Path) -> None:
    if is_rebase_in_progress(wt_dir):
        _git(wt_dir, "rebase", "--abort", check=False)


def is_rebase_cleanly_completed(
    wt_dir: Path,
    target_ref: str,
    *,
    conflict_files: list[str] | None = None,
) -> bool:
    """Return True iff no rebase is in progress, HEAD includes target_ref, working tree is clean, and no conflict markers remain."""
    if not wt_dir.is_dir() or is_rebase_in_progress(wt_dir):
        return False
    if target_ref:
        anc = _git(wt_dir, "merge-base", "--is-ancestor", target_ref, "HEAD", check=False)
        if anc.returncode != 0:
            return False
    status = _git(wt_dir, "status", "--porcelain", check=False)
    if status.returncode != 0 or status.stdout.strip():
        return False
    diff_chk = _git(wt_dir, "diff", "--check", check=False)
    if diff_chk.returncode != 0:
        return False
    for rel in conflict_files or []:
        fp = wt_dir / rel
        if not fp.is_file():
            continue
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        has_start = any(ln.startswith("<<<<<<< ") or ln == "<<<<<<<" for ln in lines)
        has_mid = any(ln == "=======" for ln in lines)
        has_end = any(ln.startswith(">>>>>>> ") or ln == ">>>>>>>" for ln in lines)
        if has_start and has_mid and has_end:
            return False
    return True


def cleanup_interrupted_git_state(wt_dir: Path, *, abort_in_progress: bool = True) -> dict[str, Any]:
    """Remove stale per-worktree lock files and optionally abort any half-finished rebase/merge after a restart."""
    cleaned: dict[str, Any] = {"aborted_rebase": False, "aborted_merge": False, "removed_locks": []}
    gdir = _git_dir(wt_dir)
    if gdir is None:
        return cleaned

    for lock_name in ("index.lock", "HEAD.lock"):
        lock_path = gdir / lock_name
        if lock_path.is_file():
            try:
                lock_path.unlink()
                cleaned["removed_locks"].append(lock_name)
            except OSError:
                pass

    if abort_in_progress and is_rebase_in_progress(wt_dir):
        _git(wt_dir, "rebase", "--abort", check=False)
        cleaned["aborted_rebase"] = True
        if is_rebase_in_progress(wt_dir):
            for dname in ("rebase-merge", "rebase-apply"):
                dpath = gdir / dname
                if dpath.exists():
                    shutil.rmtree(dpath, ignore_errors=True)

    if abort_in_progress and (gdir / "MERGE_HEAD").exists():
        _git(wt_dir, "merge", "--abort", check=False)
        cleaned["aborted_merge"] = True

    return cleaned


def sync_local_default_branch(repo: Path, default_branch: str) -> None:
    """Best-effort fast-forward of local default_branch to origin/<default_branch> without clobbering dirty files."""
    if not repo.is_dir():
        return
    if _git(repo, "remote", "get-url", "origin", check=False).returncode != 0:
        return
    _git(repo, "fetch", "origin", default_branch, check=False, timeout=45)
    repo_dirty = bool(_git(repo, "status", "--porcelain", check=False).stdout.strip())
    cur_branch = _git(repo, "branch", "--show-current", check=False).stdout.strip()
    if not repo_dirty and cur_branch == default_branch:
        _git(repo, "merge", "--ff-only", f"origin/{default_branch}", check=False)


def complete_merge_and_push(
    *,
    repo: Path,
    wt_dir: Path,
    branch: str,
    default_branch: str,
    target_ref: str,
    has_origin: bool,
    push: bool = True,
) -> dict[str, Any]:
    """Push from worktree FIRST (never polluting local default_branch on GH006 rejection), then sync local."""
    if is_rebase_in_progress(wt_dir):
        return {"ok": False, "error": "Rebase is still in progress"}

    head = _git(wt_dir, "rev-parse", "HEAD").stdout.strip()

    if push and has_origin:
        # Push directly from the worktree branch to origin/<default_branch> BEFORE touching local checkout.
        ps = _git(wt_dir, "push", "origin", f"{branch}:{default_branch}", check=False, timeout=90)
        if ps.returncode != 0:
            err = (ps.stderr or ps.stdout).strip()
            low = err.lower()
            protected = any(
                k in low
                for k in ("gh006", "protected branch", "required status check", "hook declined")
            )
            return {
                "ok": False,
                "protected": protected,
                "error": f"Push to origin/{default_branch} failed: {err}",
            }
        # Remote accepted! Now cleanly fast-forward the local checkout if it's clean on default_branch.
        sync_local_default_branch(repo, default_branch)
        return {"ok": True, "head": head}

    # Local-only repository (or push=False)
    repo_dirty = bool(_git(repo, "status", "--porcelain", check=False).stdout.strip())
    cur_main_branch = _git(repo, "branch", "--show-current", check=False).stdout.strip()
    if not repo_dirty and cur_main_branch == default_branch:
        mg = _git(repo, "merge", "--ff-only", branch, check=False)
        if mg.returncode != 0:
            mg = _git(repo, "merge", "--no-edit", branch, check=False)
        if mg.returncode != 0:
            return {"ok": False, "error": f"Merge failed: {mg.stderr or mg.stdout}"}
    else:
        _git(repo, "branch", "-f", default_branch, head, check=False)

    return {"ok": True, "head": head}


def merge_and_push(
    *,
    repo: Path,
    wt_dir: Path,
    branch: str,
    default_branch: str,
    title: str,
    push: bool = True,
) -> dict[str, Any]:
    """Fast, clean rebase + merge onto default_branch and push to origin."""
    rb = start_rebase_onto_target(repo=repo, wt_dir=wt_dir, default_branch=default_branch, title=title)
    if not rb["ok"]:
        abort_rebase(wt_dir)
        return {"ok": False, "error": f"Rebase onto {rb['target_ref']} had conflicts:\n{rb.get('error', '')}"}
    return complete_merge_and_push(
        repo=repo,
        wt_dir=wt_dir,
        branch=branch,
        default_branch=default_branch,
        target_ref=rb["target_ref"],
        has_origin=rb["has_origin"],
        push=push,
    )


def create_pull_request(
    *,
    repo: Path,
    wt_dir: Path,
    branch: str,
    default_branch: str,
    title: str,
    body: str,
) -> dict[str, Any]:
    """Push task branch and create (or return existing) secret-safe GitHub PR via `gh`."""
    safe_title = redact_secrets(title).strip()[:120] or f"Update on {branch}"
    commit_wip_if_dirty(wt_dir, safe_title)
    ps = _git(wt_dir, "push", "-u", "origin", branch, "--force-with-lease", check=False, timeout=90)
    if ps.returncode != 0:
        return {"ok": False, "error": f"git push failed: {ps.stderr or ps.stdout}"}

    gh = shutil.which("gh")
    if not gh:
        return {"ok": False, "error": "gh CLI not installed"}

    env = _gh_env()
    # Check existing PR first
    chk = subprocess.run(
        [gh, "pr", "view", branch, "--json", "url,number"],
        cwd=str(wt_dir),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if chk.returncode == 0 and "http" in chk.stdout:
        try:
            info = json.loads(chk.stdout)
            url = info.get("url", "")
            if url:
                return {"ok": True, "pr_url": url, "pr_number": info.get("number")}
        except Exception:
            pass

    safe_body = (body or "").strip()
    if not safe_body:
        # Build a clean public-safe fallback from commits & diffstat (never raw prompt)
        log = _git(wt_dir, "log", f"origin/{default_branch}..HEAD", "--pretty=format:- %s", check=False).stdout.strip()
        stat = _git(wt_dir, "diff", "--stat", f"origin/{default_branch}..HEAD", check=False).stdout.strip()
        parts = ["### Summary"]
        if log:
            parts.append(log)
        if stat:
            parts.append(f"```\n{stat[-2000:]}\n```")
        safe_body = "\n\n".join(parts)
    safe_body = redact_secrets(safe_body)

    cr = subprocess.run(
        [gh, "pr", "create", "--base", default_branch, "--head", branch, "--title", safe_title, "--body", safe_body[:8000]],
        cwd=str(wt_dir),
        capture_output=True,
        text=True,
        env=env,
        timeout=45,
    )
    if cr.returncode != 0:
        return {"ok": False, "error": (cr.stderr or cr.stdout).strip()}
    pr_url = cr.stdout.strip().splitlines()[-1]
    return {"ok": True, "pr_url": pr_url}


_META_CHECK_TOKENS: tuple[str, ...] = (
    "dev tip",
    "lint and tests",
    "all checks",
    "merge gate",
    "ci gate",
    "summary",
)


def _is_meta_check_name(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(tok in low for tok in _META_CHECK_TOKENS)


def prioritize_failed_checks(failed: list[dict[str, str]]) -> list[dict[str, str]]:
    """Deduplicate failed checks and rank concrete root-cause jobs ahead of meta/join gates."""
    deduped: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for item in failed or []:
        name = str(item.get("name") or "check").strip()
        key = name.lower()
        if key in seen_names:
            # Prefer an entry that has a run_id if the earlier duplicate lacked one
            if item.get("run_id") or item.get("conclusion"):
                for existing in deduped:
                    if existing["name"].lower() == key:
                        if item.get("run_id") and not existing.get("run_id"):
                            existing["run_id"] = str(item.get("run_id") or "")
                        if item.get("details_url") and not existing.get("details_url"):
                            existing["details_url"] = str(item.get("details_url") or "")
                        if item.get("conclusion") and not existing.get("conclusion"):
                            existing["conclusion"] = str(item.get("conclusion") or "")
                        break
            continue
        seen_names.add(key)
        entry: dict[str, str] = {
            "name": name,
            "details_url": str(item.get("details_url") or ""),
            "run_id": str(item.get("run_id") or ""),
        }
        if item.get("conclusion"):
            entry["conclusion"] = str(item.get("conclusion") or "")
        deduped.append(entry)
    concrete = [c for c in deduped if not _is_meta_check_name(c["name"])]
    meta = [c for c in deduped if _is_meta_check_name(c["name"])]
    return concrete + meta


def inspect_branch_checks(repo: Path, branch: str, *, sha: str = "") -> dict[str, Any]:
    """Inspect GitHub Actions check-runs on `origin/<branch>` (or explicit `sha`).

    Returns `state`: `'none' | 'pending' | 'success' | 'failed'`.
    Gracefully returns `state='none'` for local-only repos, offline environments, or branches
    without push CI workflows so callers never block unnecessarily.
    """
    head_sha = (sha or "").strip() or get_branch_head(repo, branch, fetch=False)
    empty = {
        "ok": True,
        "sha": head_sha,
        "state": "none",
        "checks_pending": [],
        "checks_failed": [],
        "checks_passed": [],
    }
    if not head_sha:
        return empty
    slug = detect_repo_slug(repo)
    gh = shutil.which("gh")
    if not slug or not gh:
        return empty
    try:
        r = subprocess.run(
            [gh, "api", f"repos/{slug}/commits/{head_sha}/check-runs?per_page=100"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            env=_gh_env(),
            timeout=30,
        )
    except Exception:
        return {**empty, "ok": False}
    if r.returncode != 0:
        return {**empty, "ok": False}
    try:
        payload = json.loads(r.stdout or "{}")
    except Exception:
        return {**empty, "ok": False}

    runs = payload.get("check_runs") or []
    if not runs:
        return empty

    # Keep the latest check-run (highest numeric id) per check name so reruns replace stale results.
    latest_by_name: dict[str, dict[str, Any]] = {}
    for run in runs:
        name = str(run.get("name") or "check").strip()
        rid = int(run.get("id") or 0)
        prev = latest_by_name.get(name)
        if prev is None or rid >= int(prev.get("id") or 0):
            latest_by_name[name] = run

    pending: list[str] = []
    failed: list[dict[str, str]] = []
    passed: list[str] = []
    for name, run in latest_by_name.items():
        st = (run.get("status") or "").upper()
        conc = (run.get("conclusion") or "").upper()
        details_url = str(run.get("details_url") or run.get("html_url") or "")
        if st != "COMPLETED":
            pending.append(name)
        elif conc in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            passed.append(name)
        elif conc in ("CANCELLED", "STALE"):
            # Concurrency-cancelled or superseded runs are not code failures.
            continue
        else:
            m = re.search(r"/actions/runs/(\d+)", details_url)
            failed.append(
                {
                    "name": name,
                    "details_url": details_url,
                    "run_id": m.group(1) if m else "",
                    "conclusion": conc,
                }
            )

    failed = prioritize_failed_checks(failed)
    if pending:
        state = "pending"
    elif failed:
        state = "failed"
    elif passed:
        state = "success"
    else:
        state = "none"

    return {
        "ok": True,
        "sha": head_sha,
        "state": state,
        "checks_pending": pending,
        "checks_failed": failed,
        "checks_passed": passed,
    }


def inspect_pull_request(repo_or_wt: Path, pr_ref: str) -> dict[str, Any]:
    """Query GitHub PR state, mergeability, and CI check status via `gh`."""
    gh = shutil.which("gh")
    if not gh:
        return {"ok": False, "error": "gh CLI not installed"}
    r = subprocess.run(
        [
            gh,
            "pr",
            "view",
            pr_ref,
            "--json",
            "number,url,state,isDraft,mergeStateStatus,headRefOid,createdAt,statusCheckRollup",
        ],
        cwd=str(repo_or_wt),
        capture_output=True,
        text=True,
        env=_gh_env(),
        timeout=30,
    )
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout).strip()}
    try:
        data = json.loads(r.stdout or "{}")
    except Exception as exc:
        return {"ok": False, "error": f"Failed to parse gh pr view: {exc}"}

    pending: list[str] = []
    failed: list[dict[str, str]] = []
    passed: list[str] = []
    for c in data.get("statusCheckRollup") or []:
        tname = c.get("__typename", "")
        name = c.get("name") or c.get("context") or "check"
        details_url = c.get("detailsUrl") or c.get("targetUrl") or ""
        if tname == "StatusContext":
            st = (c.get("state") or "").upper()
            if st == "PENDING":
                pending.append(name)
            elif st == "SUCCESS":
                passed.append(name)
            else:
                failed.append({"name": name, "details_url": details_url, "run_id": ""})
        else:
            st = (c.get("status") or "").upper()
            conc = (c.get("conclusion") or "").upper()
            if st != "COMPLETED":
                pending.append(name)
            elif conc in ("SUCCESS", "NEUTRAL", "SKIPPED"):
                passed.append(name)
            elif conc in ("CANCELLED", "STALE"):
                # Concurrency-cancelled or superseded runs are not code failures.
                continue
            else:
                m = re.search(r"/actions/runs/(\d+)", details_url)
                failed.append({"name": name, "details_url": details_url, "run_id": m.group(1) if m else ""})

    failed = prioritize_failed_checks(failed)
    if failed:
        summary = f"CI failed: {', '.join(f['name'] for f in failed[:3])}"
    elif pending:
        summary = f"CI running ({len(passed)} passed, {len(pending)} pending)"
    elif passed:
        summary = f"CI passed ({len(passed)} checks)"
    else:
        summary = "CI pending"

    return {
        "ok": True,
        "number": data.get("number"),
        "url": data.get("url", ""),
        "state": (data.get("state") or "").upper(),
        "is_draft": bool(data.get("isDraft")),
        "merge_state": (data.get("mergeStateStatus") or "UNKNOWN").upper(),
        "head_sha": (data.get("headRefOid") or "").strip(),
        "created_at": (data.get("createdAt") or "").strip(),
        "checks_pending": pending,
        "checks_failed": failed,
        "checks_passed": passed,
        "summary": summary,
    }


_DEPLOY_WORKFLOW_TOKENS: tuple[str, ...] = ("deploy", "release", "publish")
_DEPLOY_RUNNING_STATUSES: tuple[str, ...] = ("queued", "in_progress", "waiting", "pending", "requested")
_DEPLOY_FAILURE_CONCLUSIONS: tuple[str, ...] = (
    "failure",
    "startup_failure",
    "action_required",
)

_INFRA_FAILURE_CONCLUSIONS: frozenset[str] = frozenset({"TIMED_OUT", "STARTUP_FAILURE"})
_INFRA_LOG_SIGNATURE_RE = re.compile(
    r"(?i)("
    r"runner\s+has\s+received\s+a\s+shutdown\s+signal"
    r"|lost\s+communication\s+with\s+the\s+server"
    r"|self-hosted\s+runner.*(?:lost|offline|disconnected|shutdown)"
    r"|the\s+runner\s+was\s+shut\s+down"
    r"|process\s+completed\s+with\s+exit\s+code\s+137"
    r"|(?:exit(?:ed)?\s+(?:with\s+)?code|status)\s*+(?:[:=]\s*+)?137\b"
    r"|\bsigkill\b"
    r"|signal:\s*killed"
    r"|oom[- ]?kill(?:ed|er)?"
    r"|memory-floor"
    r"|exceeded\s+the\s+maximum\s+execution\s+time"
    r")"
)


def is_likely_infra_ci_failure(
    *,
    checks_failed: list[dict[str, Any]] | None = None,
    log_text: str = "",
    conclusion: str = "",
    has_run_id: bool = False,
) -> tuple[bool, str]:
    """Detect likely runner/infrastructure/timeout CI failures that merit `gh run rerun --failed` before coding."""
    top_conc = (conclusion or "").strip().upper()
    if top_conc in _INFRA_FAILURE_CONCLUSIONS:
        return True, f"conclusion={top_conc}"
    any_run_id = has_run_id
    for chk in checks_failed or []:
        if not isinstance(chk, dict):
            continue
        if (chk.get("run_id") or "").strip():
            any_run_id = True
        c_up = str(chk.get("conclusion") or "").strip().upper()
        if c_up in _INFRA_FAILURE_CONCLUSIONS:
            return True, f"conclusion={c_up}"
    text = (log_text or "").strip()
    if any_run_id and not text:
        return True, "empty_failed_logs"
    if text and _INFRA_LOG_SIGNATURE_RE.search(text):
        return True, "runner_or_sigkill_signature"
    return False, ""


def rerun_failed_workflow_run(repo_or_wt: Path, run_id: str) -> dict[str, Any]:
    """Re-run only failed jobs of a GitHub Actions workflow run via `gh run rerun <run_id> --failed`."""
    gh = shutil.which("gh")
    rid = (run_id or "").strip()
    if not gh or not rid:
        return {"ok": False, "error": "gh CLI not installed or missing run_id"}
    try:
        r = subprocess.run(
            [gh, "run", "rerun", rid, "--failed"],
            cwd=str(repo_or_wt),
            capture_output=True,
            text=True,
            env=_gh_env(),
            timeout=45,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if r.returncode == 0:
        return {"ok": True, "run_id": rid}
    return {"ok": False, "error": (r.stderr or r.stdout).strip() or "gh run rerun failed"}


def inspect_deploy_runs(repo: Path, branch: str, commit_sha: str) -> dict[str, Any]:
    """Inspect post-merge GitHub Actions deploy/release/publish workflow runs for `commit_sha` on `branch`."""
    empty: dict[str, Any] = {
        "ok": True,
        "state": "none",
        "run_id": "",
        "run_url": "",
        "workflow_name": "",
    }
    br = (branch or "").strip()
    sha = (commit_sha or "").strip()
    if not repo.is_dir() or not br or not sha:
        return empty
    gh = shutil.which("gh")
    if not gh:
        return {**empty, "ok": False, "error": "gh CLI not installed"}
    try:
        r = subprocess.run(
            [
                gh,
                "run",
                "list",
                "--branch",
                br,
                "--commit",
                sha,
                "--limit",
                "10",
                "--json",
                "databaseId,workflowName,status,conclusion,url",
            ],
            cwd=str(repo),
            capture_output=True,
            text=True,
            env=_gh_env(),
            timeout=30,
        )
    except Exception as exc:
        return {**empty, "ok": False, "error": str(exc)}
    if r.returncode != 0:
        return {**empty, "ok": False, "error": (r.stderr or r.stdout).strip()}
    try:
        runs = json.loads(r.stdout or "[]")
    except Exception as exc:
        return {**empty, "ok": False, "error": f"Failed to parse gh run list: {exc}"}
    if not isinstance(runs, list) or not runs:
        return empty

    # Keep the latest run (highest databaseId) per matching deploy workflow name so reruns supersede stale results.
    latest_by_workflow: dict[str, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        wf_name = str(run.get("workflowName") or "").strip()
        wf_low = wf_name.lower()
        if not wf_low or not any(tok in wf_low for tok in _DEPLOY_WORKFLOW_TOKENS):
            continue
        try:
            rid = int(run.get("databaseId") or 0)
        except (TypeError, ValueError):
            rid = 0
        prev = latest_by_workflow.get(wf_low)
        if prev is None:
            latest_by_workflow[wf_low] = run
        else:
            try:
                prev_rid = int(prev.get("databaseId") or 0)
            except (TypeError, ValueError):
                prev_rid = 0
            if rid > prev_rid:
                latest_by_workflow[wf_low] = run

    if not latest_by_workflow:
        return empty

    def _pack(state: str, run: dict[str, Any]) -> dict[str, Any]:
        raw_id = run.get("databaseId")
        return {
            "ok": True,
            "state": state,
            "run_id": "" if raw_id is None else str(raw_id),
            "run_url": str(run.get("url") or "").strip(),
            "workflow_name": str(run.get("workflowName") or "").strip(),
            "conclusion": str(run.get("conclusion") or "").strip().lower(),
        }

    matched = list(latest_by_workflow.values())
    for run in matched:
        st = str(run.get("status") or "").strip().lower()
        if st in _DEPLOY_RUNNING_STATUSES:
            return _pack("running", run)

    for run in matched:
        conc = str(run.get("conclusion") or "").strip().lower()
        if conc in _DEPLOY_FAILURE_CONCLUSIONS:
            return _pack("failure", run)

    for run in matched:
        conc = str(run.get("conclusion") or "").strip().lower()
        if conc == "success":
            return _pack("success", run)

    return empty


def fetch_failed_run_logs(repo_or_wt: Path, run_id: str) -> str:
    """Pull failed GitHub Actions job logs for a run_id so the agent can self-heal."""
    gh = shutil.which("gh")
    if not gh or not run_id:
        return ""
    try:
        r = subprocess.run(
            [gh, "run", "view", str(run_id), "--log-failed"],
            cwd=str(repo_or_wt),
            capture_output=True,
            text=True,
            env=_gh_env(),
            timeout=45,
        )
        out = (r.stdout or r.stderr or "").strip()
        return out[-6000:] if len(out) > 6000 else out
    except Exception:
        return ""


def merge_pull_request(repo_or_wt: Path, pr_ref: str, *, delete_branch: bool = True) -> dict[str, Any]:
    """Merge a green GitHub PR via `gh`, adapting to the repo's allowed merge strategy."""
    gh = shutil.which("gh")
    if not gh:
        return {"ok": False, "error": "gh CLI not installed"}
    env = _gh_env()
    last_err = ""
    for flag in ("--merge", "--squash", "--rebase"):
        cmd = [gh, "pr", "merge", pr_ref, flag]
        if delete_branch:
            cmd.append("--delete-branch")
        r = subprocess.run(
            cmd,
            cwd=str(repo_or_wt),
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        if r.returncode == 0:
            return {"ok": True, "strategy": flag.lstrip("-")}
        last_err = (r.stderr or r.stdout).strip()
        if "not allowed" not in last_err.lower() and "method" not in last_err.lower():
            break
    return {"ok": False, "error": last_err or "gh pr merge failed"}


def update_pull_request_branch(repo: Path, pr_url: str) -> dict[str, Any]:
    """Update a PR branch with its base branch via `gh pr update-branch` (clean GitHub API merge)."""
    gh = shutil.which("gh")
    if not gh:
        return {"ok": False, "error": "gh CLI not installed"}
    try:
        r = subprocess.run(
            [gh, "pr", "update-branch", pr_url],
            cwd=str(repo),
            capture_output=True,
            text=True,
            env=_gh_env(),
            timeout=60,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if r.returncode == 0:
        return {"ok": True, "output": (r.stdout or "").strip()}
    return {"ok": False, "error": (r.stderr or r.stdout).strip() or "gh pr update-branch failed"}


def sync_release_back_to_default(repo: Path, default_branch: str, release_branch: str) -> dict[str, Any]:
    """Best-effort fast-forward sync of origin/<release_branch> back into origin/<default_branch>.

    Only pushes when origin/<default_branch> is an ancestor of origin/<release_branch> (no divergence)
    and never force-pushes, so concurrent commits on default_branch are never overwritten.
    """
    if not repo.is_dir() or not default_branch or not release_branch or default_branch == release_branch:
        return {"ok": True, "synced": False}
    if _git(repo, "remote", "get-url", "origin", check=False).returncode != 0:
        return {"ok": True, "synced": False}
    _git(repo, "fetch", "origin", default_branch, release_branch, check=False, timeout=45)
    def_r = _git(repo, "rev-parse", "--verify", f"origin/{default_branch}", check=False)
    rel_r = _git(repo, "rev-parse", "--verify", f"origin/{release_branch}", check=False)
    if def_r.returncode != 0 or rel_r.returncode != 0:
        return {"ok": False, "synced": False, "error": "Remote branch ref not found"}
    def_sha = def_r.stdout.strip()
    rel_sha = rel_r.stdout.strip()
    if not def_sha or not rel_sha:
        return {"ok": False, "synced": False, "error": "Empty branch SHA"}
    if def_sha == rel_sha:
        sync_local_default_branch(repo, default_branch)
        return {"ok": True, "synced": False, "already_synced": True}
    anc = _git(repo, "merge-base", "--is-ancestor", def_sha, rel_sha, check=False)
    if anc.returncode != 0:
        return {"ok": True, "synced": False, "diverged": True}
    ps = _git(repo, "push", "origin", f"{rel_sha}:refs/heads/{default_branch}", check=False, timeout=60)
    if ps.returncode != 0:
        return {"ok": False, "synced": False, "error": (ps.stderr or ps.stdout).strip()}
    sync_local_default_branch(repo, default_branch)
    return {"ok": True, "synced": True, "commit": rel_sha}


def count_unreleased_commits(repo: Path, default_branch: str, release_branch: str) -> tuple[int, list[str]]:
    """Return (count, recent_subjects) of commits on default_branch not yet in release_branch."""
    if not repo.is_dir() or not release_branch or release_branch == default_branch:
        return 0, []
    has_origin = _git(repo, "remote", "get-url", "origin", check=False).returncode == 0
    if has_origin:
        _git(repo, "fetch", "origin", default_branch, release_branch, check=False, timeout=45)
        src = f"origin/{default_branch}"
        dst = f"origin/{release_branch}"
    else:
        src = default_branch
        dst = release_branch
    if _git(repo, "rev-parse", "--verify", src, check=False).returncode != 0:
        return 0, []
    if _git(repo, "rev-parse", "--verify", dst, check=False).returncode != 0:
        return 0, []
    r = _git(repo, "log", f"{dst}..{src}", "--pretty=format:%s", "--max-count=30", check=False)
    subjects = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    cnt_r = _git(repo, "rev-list", "--count", f"{dst}..{src}", check=False)
    try:
        cnt = int(cnt_r.stdout.strip() or "0")
    except ValueError:
        cnt = len(subjects)
    return cnt, subjects


def get_branch_head(repo: Path, default_branch: str, *, fetch: bool = False) -> str:
    """Return the commit SHA at origin/<default_branch> (when origin exists) or local <default_branch>/HEAD."""
    if not repo.is_dir():
        return ""
    has_origin = _git(repo, "remote", "get-url", "origin", check=False).returncode == 0
    if has_origin and fetch:
        _git(repo, "fetch", "origin", default_branch, check=False, timeout=45)
    candidates = [f"origin/{default_branch}", default_branch, "HEAD"] if has_origin else [default_branch, "HEAD"]
    for ref in candidates:
        r = _git(repo, "rev-parse", "--verify", ref, check=False)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return ""


def is_commit_ancestor_or_equal(repo: Path, older: str, newer: str, *, strict: bool = False) -> bool:
    """Return True if `older` is equal to or an ancestor of `newer`.

    When `strict=False` (default, used for release-cursor fallbacks), a missing/GC'd `older`
    commit returns True. When `strict=True`, both commits must exist in `repo` and `older`
    must genuinely be reachable from `newer` (returning False for missing/GC'd commits).
    """
    if strict:
        if not older or not newer or not repo.is_dir():
            return False
        if _git(repo, "rev-parse", "--verify", f"{older}^{{commit}}", check=False).returncode != 0:
            return False
        if _git(repo, "rev-parse", "--verify", f"{newer}^{{commit}}", check=False).returncode != 0:
            return False
        if older == newer:
            return True
        r = _git(repo, "merge-base", "--is-ancestor", older, newer, check=False)
        return r.returncode == 0
    if not older or not newer or older == newer:
        return True
    if not repo.is_dir():
        return True
    if _git(repo, "rev-parse", "--verify", f"{older}^{{commit}}", check=False).returncode != 0:
        return True
    if _git(repo, "rev-parse", "--verify", f"{newer}^{{commit}}", check=False).returncode != 0:
        return False
    r = _git(repo, "merge-base", "--is-ancestor", older, newer, check=False)
    return r.returncode == 0


def is_commit_strictly_in_branch(repo: Path, commit: str, branch_head: str) -> bool:
    """Strict check that `commit` exists in `repo` and is equal to or an ancestor of `branch_head`."""
    return is_commit_ancestor_or_equal(repo, commit, branch_head, strict=True)


def count_commits_since(
    repo: Path,
    default_branch: str,
    since_commit: str,
    *,
    fetch: bool = True,
) -> tuple[int, list[str], str]:
    """Return (count, recent_subjects, head_sha) on origin/<default_branch> (or local) since `since_commit`."""
    if not repo.is_dir():
        return 0, [], ""
    head_sha = get_branch_head(repo, default_branch, fetch=fetch)
    if not head_sha:
        return 0, [], ""
    since = (since_commit or "").strip()
    if not since or since == head_sha:
        return 0, [], head_sha
    if _git(repo, "rev-parse", "--verify", f"{since}^{{commit}}", check=False).returncode != 0:
        subj = _git(repo, "log", "-1", "--pretty=format:%s", head_sha, check=False).stdout.strip()
        return 1, ([subj] if subj else []), head_sha
    r = _git(repo, "log", f"{since}..{head_sha}", "--pretty=format:%s", "--max-count=30", check=False)
    subjects = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    cnt_r = _git(repo, "rev-list", "--count", f"{since}..{head_sha}", check=False)
    try:
        cnt = int(cnt_r.stdout.strip() or "0")
    except ValueError:
        cnt = len(subjects)
    return cnt, subjects, head_sha


def ensure_release_pr(
    *,
    repo: Path,
    default_branch: str,
    release_branch: str,
    title: str,
    body: str,
) -> dict[str, Any]:
    """Find an existing open release PR (default_branch -> release_branch) or create one."""
    gh = shutil.which("gh")
    if not gh:
        return {"ok": False, "error": "gh CLI not installed"}
    env = _gh_env()
    chk = subprocess.run(
        [
            gh,
            "pr",
            "list",
            "--base",
            release_branch,
            "--head",
            default_branch,
            "--state",
            "open",
            "--json",
            "number,url,title",
            "--limit",
            "1",
        ],
        cwd=str(repo),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if chk.returncode == 0:
        try:
            items = json.loads(chk.stdout or "[]")
            if items and items[0].get("url"):
                return {"ok": True, "pr_url": items[0]["url"], "pr_number": items[0].get("number"), "existing": True}
        except Exception:
            pass

    safe_title = redact_secrets(title).strip()[:120] or f"Release {default_branch} to {release_branch}"
    safe_body = redact_secrets(body).strip()[:8000] or f"Automated release from `{default_branch}` to `{release_branch}`."
    cr = subprocess.run(
        [gh, "pr", "create", "--base", release_branch, "--head", default_branch, "--title", safe_title, "--body", safe_body],
        cwd=str(repo),
        capture_output=True,
        text=True,
        env=env,
        timeout=45,
    )
    if cr.returncode != 0:
        return {"ok": False, "error": (cr.stderr or cr.stdout).strip()}
    pr_url = cr.stdout.strip().splitlines()[-1]
    return {"ok": True, "pr_url": pr_url, "existing": False}


def release_direct_push(repo: Path, default_branch: str, release_branch: str) -> dict[str, Any]:
    """Attempt direct push of origin/<default_branch> to origin/<release_branch> (for unprotected release branches)."""
    has_origin = _git(repo, "remote", "get-url", "origin", check=False).returncode == 0
    if not has_origin:
        r = _git(repo, "branch", "-f", release_branch, default_branch, check=False)
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout).strip()}
        return {"ok": True}
    _git(repo, "fetch", "origin", default_branch, release_branch, check=False, timeout=45)
    ps = _git(repo, "push", "origin", f"origin/{default_branch}:refs/heads/{release_branch}", check=False, timeout=90)
    if ps.returncode != 0:
        err = (ps.stderr or ps.stdout).strip()
        low = err.lower()
        protected = any(k in low for k in ("gh006", "protected branch", "required status check", "hook declined"))
        return {"ok": False, "protected": protected, "error": err}
    return {"ok": True}


def remove_worktree(repo: Path, wt_dir: Path, branch: str = "") -> None:
    """Fast, crash-safe worktree removal: atomic rename + sync prune, then async background delete."""
    trash_dir: Path | None = None
    try:
        if wt_dir.exists():
            candidate = wt_dir.parent / f".trash-{wt_dir.name}-{uuid.uuid4().hex[:8]}"
            try:
                wt_dir.rename(candidate)
                trash_dir = candidate
            except OSError:
                _git(repo, "worktree", "remove", "--force", str(wt_dir), check=False, timeout=15)
                if wt_dir.exists():
                    trash_dir = wt_dir
    except OSError:
        pass
    _git(repo, "worktree", "prune", check=False, timeout=15)
    if branch:
        _git(repo, "branch", "-D", branch, check=False, timeout=15)
    if trash_dir is not None:
        def _bg_delete(p: Path) -> None:
            try:
                shutil.rmtree(p, ignore_errors=True)
            except Exception:
                pass

        threading.Thread(target=_bg_delete, args=(trash_dir,), name="wb-wt-trash", daemon=True).start()
