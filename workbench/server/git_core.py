"""Core git subprocess wrapper, per-repo cross-process lock, secret redaction, and worktree tree helpers."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import fnmatch
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Iterator


_REPO_LOCKS_GUARD = threading.Lock()
_REPO_RLOCKS: dict[str, threading.RLock] = {}
_REPO_LOCK_LOCAL = threading.local()


def _repo_lock_file_path(repo: Path) -> Path | None:
    """Resolve `<common-git-dir>/wb-repo.lock` for a main repo, worktree, or bare repo without spawning git."""
    try:
        resolved = repo.resolve()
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


@contextmanager
def repo_git_lock(repo: Path) -> Iterator[None]:
    """Per-repo reentrant thread + cross-process advisory file lock (`.git/wb-repo.lock`).

    Always acquired strictly inside any `merge_lock` so threads and detached release helpers
    coordinate `.git` mutations cleanly without deadlocking.
    """
    lock_path = _repo_lock_file_path(repo)
    if lock_path is None:
        yield
        return
    key = str(lock_path)
    with _REPO_LOCKS_GUARD:
        rlock = _REPO_RLOCKS.get(key)
        if rlock is None:
            rlock = threading.RLock()
            _REPO_RLOCKS[key] = rlock

    depths: dict[str, int] = getattr(_REPO_LOCK_LOCAL, "depths", None)  # type: ignore[assignment]
    if depths is None:
        depths = {}
        _REPO_LOCK_LOCAL.depths = depths

    rlock.acquire()
    lock_fh = None
    depth = depths.get(key, 0)
    try:
        if depth == 0:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_fh = open(lock_path, "a+", encoding="utf-8")
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        depths[key] = depth + 1
        try:
            yield
        finally:
            new_depth = depths.get(key, 1) - 1
            if new_depth <= 0:
                depths.pop(key, None)
            else:
                depths[key] = new_depth
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                lock_fh.close()
            except OSError:
                pass
        rlock.release()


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
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED_TOKEN]"),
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
    "*.props",
    "*.targets",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "tsconfig.json",
    "flake.*",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "justfile",
    "Justfile",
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
