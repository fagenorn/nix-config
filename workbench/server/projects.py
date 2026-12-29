"""Effortless project discovery, stack detection, onboarding, and bootstrapping."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .db import Database
from .git_ops import detect_default_branch, detect_repo_slug, get_branch_head, is_branch_protected

_GITHUB_ORG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_CLONE_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SCP_GIT_URL_RE = re.compile(r"^git@[A-Za-z0-9][A-Za-z0-9._-]*:[A-Za-z0-9._/@~+-]+$")


def _is_safe_project_filename(name: str) -> bool:
    return bool(name) and not name.startswith("-") and not any(ord(ch) < 32 or ord(ch) == 127 for ch in name)


def _git_commit_env(repo: Path) -> dict[str, str]:
    """Build git subprocess env with safe fallback author/committer identity if unset in git config."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    has_name = bool(env.get("GIT_AUTHOR_NAME") or env.get("GIT_COMMITTER_NAME"))
    has_email = bool(env.get("GIT_AUTHOR_EMAIL") or env.get("GIT_COMMITTER_EMAIL"))
    if not has_name:
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), "config", "user.name"],
                capture_output=True,
                text=True,
                timeout=5,
                env=env,
            )
            has_name = r.returncode == 0 and bool(r.stdout.strip())
        except Exception:
            has_name = False
    if not has_email:
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), "config", "user.email"],
                capture_output=True,
                text=True,
                timeout=5,
                env=env,
            )
            has_email = r.returncode == 0 and bool(r.stdout.strip())
        except Exception:
            has_email = False
    if not has_name:
        env.setdefault("GIT_AUTHOR_NAME", "Workbench")
        env.setdefault("GIT_COMMITTER_NAME", "Workbench")
    if not has_email:
        env.setdefault("GIT_AUTHOR_EMAIL", "workbench@localhost")
        env.setdefault("GIT_COMMITTER_EMAIL", "workbench@localhost")
    return env


def _canonical_remote_id(raw_url: str) -> str:
    """Normalize a git remote URL to a canonical 'host/path' identifier for mismatch detection."""
    u = (raw_url or "").strip()
    if not u:
        return ""
    if u.startswith("git@") and ":" in u and "://" not in u:
        host_part, path_part = u[4:].split(":", 1)
        host = host_part.strip().lower()
        path = path_part.strip().strip("/").removesuffix(".git").lower()
        return f"{host}/{path}" if host and path else ""
    parsed = urlparse(u)
    host = (parsed.hostname or "").strip().lower()
    path = (parsed.path or "").strip().strip("/").removesuffix(".git").lower()
    if host and path:
        return f"{host}/{path}"
    return u.rstrip("/").removesuffix(".git").lower()


def _has_git_branch(repo: Path, branch: str, *, timeout: int = 5) -> bool:
    for ref in (f"origin/{branch}", f"refs/heads/{branch}"):
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--verify", ref],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if r.returncode == 0:
                return True
        except (subprocess.TimeoutExpired, OSError):
            return False
    return False


def _justfile_has_target(repo: Path, target: str) -> bool:
    for name in ("justfile", "Justfile"):
        jf = repo / name
        if jf.is_file():
            try:
                text = jf.read_text(encoding="utf-8", errors="replace")
            except Exception:
                return False
            pat = rf"(?m)^@?{re.escape(target)}(?:[ \t][^:\n]*)?:(?!=)"
            return bool(re.search(pat, text))
    return False


def detect_project_info(repo: Path, *, git_timeout: int = 5) -> dict[str, str]:
    """Auto-detect stack, verification command, and unified release convention (branch promotion or command activation)."""
    info = detect_stack_and_commands(repo)
    files = {p.name for p in repo.iterdir()} if repo.is_dir() else set()
    default_branch = detect_default_branch(repo, timeout=git_timeout)
    repo_slug = detect_repo_slug(repo, timeout=git_timeout)

    release_branch = ""
    deploy_cmd = info.get("deploy_cmd", "")
    release_mode = "none"

    has_dev = _has_git_branch(repo, "dev", timeout=git_timeout)
    has_main = _has_git_branch(repo, "main", timeout=git_timeout)

    if has_dev and has_main:
        release_branch = "main"
        release_mode = "manual"
    elif "flake.nix" in files and _justfile_has_target(repo, "switch"):
        deploy_cmd = "just switch"
        release_mode = "manual"
    elif _justfile_has_target(repo, "release"):
        deploy_cmd = "just release"
        release_mode = "manual"
    elif _justfile_has_target(repo, "deploy"):
        deploy_cmd = "just deploy"
        release_mode = "manual"
    elif "fly.toml" in files:
        deploy_cmd = "fly deploy"
        release_mode = "manual"

    return {
        "stack": info["stack"],
        "verify_cmd": info["verify_cmd"],
        "deploy_cmd": deploy_cmd,
        "default_branch": default_branch,
        "repo_slug": repo_slug,
        "release_branch": release_branch,
        "release_mode": release_mode,
    }


_DEVENV_FAST_TEST_SUFFIXES: tuple[str, ...] = (
    ":check:test:affected",
    ":test:impact",
    ":test:affected",
    ":check:test:touched",
    ":test:touched",
)


def _parse_devenv_task_names(devenv_nix: Path) -> list[str]:
    """Extract declared devenv task names from devenv.nix (ignoring commented lines)."""
    if not devenv_nix.is_file():
        return []
    try:
        text = devenv_nix.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    names: list[str] = []
    seen: set[str] = set()
    pat = re.compile(r'^\s*"([A-Za-z0-9_.:-]+)"(?:\.(?:exec|command)\s*=|\s*=\s*\{)')
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = pat.match(line)
        if m:
            name = m.group(1)
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


def detect_devenv_verify_cmd(repo: Path) -> str:
    """Detect a fast Tier-1 affected/impacted devenv test task when declared in devenv.nix.

    Intentionally prefers fast affected/impacted TIA tasks (typically 1-30s) over full lint or
    full-suite tasks (which can take minutes and belong at the branch/release gate).
    """
    names = _parse_devenv_task_names(repo / "devenv.nix")
    if not names:
        return ""
    for suffix in _DEVENV_FAST_TEST_SUFFIXES:
        for name in names:
            if name.endswith(suffix):
                return f"devenv tasks run --no-tui --show-output {name}"
    return ""


def is_weak_build_only_verify_cmd(verify_cmd: str) -> bool:
    """Return True only for legacy .NET build-only verify commands that run zero tests or lint."""
    raw = (verify_cmd or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if any(
        tok in low
        for tok in (
            "devenv tasks run",
            "dotnet test",
            "pytest",
            "unittest",
            "vitest",
            "jest",
            "pnpm ",
            "npm ",
            "cargo test",
            "go test",
            "just ",
            "lint",
            "check:test",
        )
    ):
        return False
    # Strip an optional leading `git diff --check ... &&` guard
    parts = [p.strip() for p in re.split(r"\s*&&\s*", raw) if p.strip()]
    non_diff = [p for p in parts if not p.lower().startswith("git diff --check")]
    if len(non_diff) != 1:
        return False
    cmd = non_diff[0]
    cmd = re.sub(r"^devenv\s+shell\s+--\s+", "", cmd, flags=re.IGNORECASE).strip()
    return bool(re.match(r"^dotnet\s+build\b", cmd, flags=re.IGNORECASE))


def upgrade_weak_verify_commands(db: Database) -> list[dict[str, str]]:
    """Upgrade legacy build-only .NET verify commands to fast repo-native devenv TIA tasks once."""
    upgraded: list[dict[str, str]] = []
    for proj in db.list_projects(include_archived=False):
        old_cmd = (proj.get("verify_cmd") or "").strip()
        if not is_weak_build_only_verify_cmd(old_cmd):
            continue
        repo = Path(proj["path"])
        if not repo.is_dir():
            continue
        new_cmd = detect_devenv_verify_cmd(repo)
        if not new_cmd or new_cmd == old_cmd:
            continue
        db.update_project(proj["id"], {"verify_cmd": new_cmd})
        upgraded.append(
            {
                "project_id": proj["id"],
                "name": proj.get("name", ""),
                "old": old_cmd,
                "new": new_cmd,
            }
        )
    return upgraded


def detect_stack_and_commands(repo: Path) -> dict[str, str]:
    """Auto-detect tech stack and sensible fast verification/deploy defaults (devenv-aware)."""
    files = {p.name for p in repo.iterdir()} if repo.is_dir() else set()
    has_devenv = "devenv.nix" in files
    devenv_verify = detect_devenv_verify_cmd(repo) if has_devenv else ""
    stacks: list[str] = []
    verify_cmd = devenv_verify
    deploy_cmd = ""

    slnx = sorted(f for f in files if f.endswith(".slnx") and _is_safe_project_filename(f))
    sln = sorted(f for f in files if f.endswith(".sln") and _is_safe_project_filename(f))
    if slnx or sln or any(f.endswith(".csproj") for f in files):
        stacks.append(".NET")
        if not verify_cmd:
            target = slnx[0] if slnx else (sln[0] if sln else "")
            quoted_target = f" {shlex.quote(target)}" if target else ""
            if has_devenv:
                verify_cmd = f"devenv shell -- dotnet build{quoted_target} --nologo --verbosity minimal"
            else:
                verify_cmd = f"dotnet test{quoted_target} --nologo --verbosity minimal"
    if "package.json" in files:
        stacks.append("Node/TS")
        try:
            pkg = json.loads((repo / "package.json").read_text())
            scripts = pkg.get("scripts") or {}
            runner = "pnpm" if "pnpm-lock.yaml" in files else "npm run"
            if not verify_cmd:
                if "test" in scripts:
                    cmd = f"{runner} test"
                elif "build" in scripts:
                    cmd = f"{runner} build"
                else:
                    cmd = ""
                if cmd:
                    verify_cmd = f"devenv shell -- {cmd}" if has_devenv else cmd
        except Exception:
            pass
    if "pyproject.toml" in files or "requirements.txt" in files or "setup.py" in files:
        stacks.append("Python")
        if not verify_cmd:
            cmd = "pytest -q" if shutil.which("pytest") else "python3 -m unittest discover -q"
            verify_cmd = f"devenv shell -- {cmd}" if has_devenv else cmd
    if "Cargo.toml" in files:
        stacks.append("Rust")
        if not verify_cmd:
            verify_cmd = "devenv shell -- cargo test" if has_devenv else "cargo test"
    if "go.mod" in files:
        stacks.append("Go")
        if not verify_cmd:
            verify_cmd = "devenv shell -- go test ./..." if has_devenv else "go test ./..."
    if "flake.nix" in files:
        stacks.append("Nix")
        if not verify_cmd and "justfile" in files:
            verify_cmd = "just test-touched"
    if "railway.toml" in files:
        stacks.append("Railway")

    return {
        "stack": " + ".join(stacks) if stacks else "General",
        "verify_cmd": verify_cmd,
        "deploy_cmd": deploy_cmd,
    }


def scan_local_repos(extra_roots: list[Path] | None = None) -> list[dict[str, Any]]:
    """Scan ~/Projects and ~/tmp for git repositories ready to onboard in 1 click."""
    roots = [Path.home() / "Projects", Path.home() / "tmp"]
    if extra_roots:
        roots.extend(extra_roots)
    seen: set[str] = set()
    results: list[dict[str, Any]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if not (child / ".git").exists():
                continue
            resolved = str(child.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                info = detect_project_info(child, git_timeout=5)
            except Exception:
                continue
            results.append(
                {
                    "name": child.name,
                    "path": resolved,
                    "repo_slug": info["repo_slug"],
                    "default_branch": info["default_branch"],
                    "stack": info["stack"],
                    "verify_cmd": info["verify_cmd"],
                    "deploy_cmd": info["deploy_cmd"],
                    "release_branch": info["release_branch"],
                }
            )
    return results


def onboard_local_project(
    db: Database,
    *,
    path: str,
    name: str = "",
    verify_cmd: str | None = None,
    deploy_cmd: str | None = None,
    ship_mode: str | None = None,
    default_backend: str = "",
    default_model: str = "",
    instructions: str = "",
) -> dict[str, Any]:
    raw_path = (path or "").strip()
    if not raw_path:
        raise ValueError("Directory path is required")
    p = Path(raw_path).expanduser().resolve()
    home_resolved = Path.home().expanduser().resolve()
    if p == Path("/") or p == p.parent or p == home_resolved:
        raise ValueError(f"Refusing to onboard protected directory: {p}")
    if not p.is_dir():
        raise ValueError(f"Directory does not exist: {p}")
    if not (p / ".git").exists():
        # Auto-init git with an initial commit so HEAD is valid for worktrees and diffs
        subprocess.run(["git", "-C", str(p), "init", "-b", "main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(p), "add", "-A"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(p), "commit", "--allow-empty", "-m", "Initial commit", "--no-gpg-sign"],
            check=True,
            capture_output=True,
            env=_git_commit_env(p),
        )
    existing = db.get_project_by_path(str(p))
    if existing:
        if int(existing.get("archived") or 0):
            return db.update_project(existing["id"], {"archived": 0}) or existing
        return existing
    info = detect_project_info(p)
    repo_slug = info["repo_slug"]
    default_branch = info["default_branch"]
    resolved_ship_mode = ship_mode
    if not resolved_ship_mode:
        resolved_ship_mode = "auto_pr" if is_branch_protected(repo_slug, default_branch) else "auto_merge"

    resolved_deploy_cmd = info["deploy_cmd"] if deploy_cmd is None else deploy_cmd
    release_branch = info["release_branch"] if info["release_branch"] != default_branch else ""
    release_mode = info["release_mode"] if (release_branch or resolved_deploy_cmd) else "none"
    release_last_commit = (
        get_branch_head(p, default_branch, fetch=False)
        if (not release_branch and resolved_deploy_cmd)
        else ""
    )
    return db.create_project(
        {
            "name": name.strip() or p.name,
            "path": str(p),
            "repo_slug": repo_slug,
            "default_branch": default_branch,
            "stack": info["stack"],
            "verify_cmd": info["verify_cmd"] if verify_cmd is None else verify_cmd,
            "deploy_cmd": resolved_deploy_cmd,
            "ship_mode": resolved_ship_mode,
            "release_branch": release_branch,
            "release_mode": release_mode,
            "release_last_commit": release_last_commit,
            "default_backend": default_backend,
            "default_model": default_model,
            "instructions": instructions,
        }
    )


def _validate_clone_target(parent: Path, raw_name: str) -> Path:
    """Validate clone/bootstrap destination stays strictly a direct non-hidden child of `parent`."""
    target_name = (raw_name or "").strip()
    if (
        not target_name
        or target_name.startswith(".")
        or target_name in (".", "..")
        or ".." in target_name
        or "/" in target_name
        or "\\" in target_name
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in target_name)
    ):
        raise ValueError(f"Invalid destination project name: {raw_name!r}")
    parent_resolved = parent.expanduser().resolve()
    dest = (parent_resolved / target_name).resolve()
    if dest.parent != parent_resolved or dest == parent_resolved:
        raise ValueError(f"Destination escapes parent directory: {raw_name!r}")
    return dest


def clone_and_onboard_github(
    db: Database,
    *,
    repo_url_or_slug: str,
    dest_parent: Path | None = None,
    name: str = "",
    ship_mode: str | None = None,
    default_backend: str = "",
    default_model: str = "",
) -> dict[str, Any]:
    raw = (repo_url_or_slug or "").strip()
    if not raw:
        raise ValueError("Repository slug or URL is required")
    if (
        raw.startswith("-")
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw)
    ):
        raise ValueError("Invalid repository slug or URL")

    if _CLONE_SLUG_RE.fullmatch(raw):
        owner_part, repo_part = raw.split("/", 1)
        if (
            owner_part in (".", "..")
            or repo_part in (".", "..")
            or owner_part.startswith((".", "-"))
            or repo_part.startswith((".", "-"))
        ):
            raise ValueError("Invalid repository slug")
        clone_url = f"git@github.com:{raw}.git"
        repo_name = repo_part
    elif _SCP_GIT_URL_RE.fullmatch(raw):
        path_after_colon = raw.split(":", 1)[1]
        if ".." in path_after_colon.split("/"):
            raise ValueError("Invalid repository URL")
        clone_url = raw
        repo_name = path_after_colon.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    else:
        low = raw.lower()
        if not low.startswith(("https://", "http://", "ssh://")):
            raise ValueError("Unsupported repository URL scheme (use https://, http://, ssh://, git@, or owner/repo)")
        parsed = urlparse(raw)
        if (parsed.scheme or "").lower() not in ("https", "http", "ssh") or not parsed.hostname:
            raise ValueError("Invalid repository URL")
        url_path = (parsed.path or "").strip("/")
        if not url_path or ".." in url_path.split("/"):
            raise ValueError("Invalid repository URL")
        clone_url = raw
        repo_name = url_path.rsplit("/", 1)[-1].removesuffix(".git")

    parent = (dest_parent or (Path.home() / "Projects")).expanduser().resolve()
    parent.mkdir(parents=True, exist_ok=True)
    target_name = name.strip() or repo_name
    dest = _validate_clone_target(parent, target_name)

    if dest.exists():
        if not (dest / ".git").exists():
            raise ValueError(f"Destination directory already exists and is not a git repository: {dest}")
        r_orig = subprocess.run(
            ["git", "-C", str(dest), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        existing_origin = r_orig.stdout.strip() if r_orig.returncode == 0 else ""
        if not existing_origin or _canonical_remote_id(existing_origin) != _canonical_remote_id(clone_url):
            raise ValueError(f"Destination directory already exists with a different origin remote: {dest}")
    else:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        r = subprocess.run(["git", "clone", "--", clone_url, str(dest)], capture_output=True, text=True, timeout=180, env=env)
        if r.returncode != 0:
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
            # Fallback to `gh repo clone` if SSH key isn't set for this remote
            gh = shutil.which("gh")
            if gh:
                env.pop("GITHUB_TOKEN", None)
                env.pop("GH_TOKEN", None)
                r2 = subprocess.run([gh, "repo", "clone", raw, str(dest)], capture_output=True, text=True, timeout=180, env=env)
                if r2.returncode != 0:
                    if dest.exists():
                        shutil.rmtree(dest, ignore_errors=True)
                    raise ValueError(f"Clone failed: {(r2.stderr or r.stderr).strip()}")
            else:
                raise ValueError(f"Clone failed: {r.stderr.strip()}")

    return onboard_local_project(
        db,
        path=str(dest),
        name=target_name,
        ship_mode=ship_mode,
        default_backend=default_backend,
        default_model=default_model,
    )


STACK_TEMPLATES: dict[str, dict[str, Any]] = {
    "web-react": {
        "label": "React + TypeScript + Vite + Tailwind",
        "stack": "Node/TS",
        "verify_cmd": "npm run build",
    },
    "python-api": {
        "label": "Python FastAPI / Service",
        "stack": "Python",
        "verify_cmd": "pytest -q",
    },
    "dotnet-api": {
        "label": ".NET 10 Web API / Service",
        "stack": ".NET",
        "verify_cmd": "dotnet test --nologo --verbosity minimal",
    },
    "fullstack-nextjs": {
        "label": "Next.js + TypeScript Full-Stack",
        "stack": "Node/TS",
        "verify_cmd": "npm run build",
    },
    "blank": {
        "label": "Blank Repository (agent decides stack)",
        "stack": "General",
        "verify_cmd": "",
    },
}


def bootstrap_new_project(
    db: Database,
    *,
    name: str,
    description: str,
    template: str = "blank",
    dest_parent: Path | None = None,
    create_github_repo: bool = False,
    github_org: str = "",
    private: bool = True,
    ship_mode: str = "auto_merge",
    default_backend: str = "",
    default_model: str = "",
) -> dict[str, Any]:
    """Create a fresh git repository with a lean AGENTS.md, optional GitHub remote, and register it."""
    clean_name = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-")
    if not clean_name:
        raise ValueError("Project name is required")

    clean_org = (github_org or "").strip()
    if clean_org and not _GITHUB_ORG_RE.fullmatch(clean_org):
        raise ValueError(f"Invalid GitHub organization or owner name: {github_org!r}")

    parent = (dest_parent or (Path.home() / "Projects")).expanduser().resolve()
    parent.mkdir(parents=True, exist_ok=True)
    dest = _validate_clone_target(parent, clean_name)
    existed_before = dest.exists()
    if existed_before and any(dest.iterdir()):
        raise ValueError(f"Target directory already exists and is not empty: {dest}")

    try:
        dest.mkdir(parents=True, exist_ok=True)
        tmpl = STACK_TEMPLATES.get(template, STACK_TEMPLATES["blank"])
        subprocess.run(["git", "-C", str(dest), "init", "-b", "main"], check=True, capture_output=True)

        (dest / "README.md").write_text(
            f"# {clean_name}\n\n{description.strip() or 'New project bootstrapped with Workbench.'}\n"
        )
        (dest / ".gitignore").write_text(
            "node_modules/\n.venv/\n__pycache__/\ndist/\nbuild/\n.env\n.DS_Store\n*.log\n"
        )
        (dest / "AGENTS.md").write_text(
            f"""# {clean_name}

{description.strip() or 'Bootstrapped project.'}

## Commands
- Verify / Test: `{tmpl['verify_cmd'] or 'add a fast test command here'}`
- Default branch: `main`

## Stack
- {tmpl['label']}

## Boundaries
- Always: write focused behavioral tests that verify real outcomes alongside code changes.
- Always: keep secrets, API keys, and `.env` files out of git, logs, and PRs.
- Always: keep this file concise (< 100 lines); place detailed guides in `docs/` and project-specific gotchas in `docs/learnings.md`.
- Never: add legacy `.claude/`, `.superpowers/`, or `CLAUDE.md` duplicates (`AGENTS.md` is the single universal entry point).
"""
        )
        subprocess.run(["git", "-C", str(dest), "add", "-A"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(dest), "commit", "-m", f"Initial scaffold for {clean_name}", "--no-gpg-sign"],
            check=True,
            capture_output=True,
            env=_git_commit_env(dest),
        )

        repo_slug = ""
        if create_github_repo:
            gh = shutil.which("gh")
            if not gh:
                raise ValueError("GitHub CLI (gh) is not installed")
            slug = f"{clean_org}/{clean_name}" if clean_org else clean_name
            vis = "--private" if private else "--public"
            env = dict(os.environ)
            env.pop("GITHUB_TOKEN", None)
            env.pop("GH_TOKEN", None)
            r = subprocess.run(
                [gh, "repo", "create", vis, "--source", str(dest), "--remote", "origin", "--push", "--", slug],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
            if r.returncode != 0:
                err_detail = (r.stderr or r.stdout or "").strip() or f"exit code {r.returncode}"
                raise ValueError(f"GitHub repository creation failed: {err_detail}")
            repo_slug = detect_repo_slug(dest)

        return db.create_project(
            {
                "name": clean_name,
                "path": str(dest.resolve()),
                "repo_slug": repo_slug,
                "default_branch": "main",
                "stack": tmpl["stack"],
                "verify_cmd": tmpl["verify_cmd"],
                "deploy_cmd": "",
                "ship_mode": ship_mode,
                "default_backend": default_backend,
                "default_model": default_model,
                "instructions": description.strip(),
            }
        )
    except Exception:
        if not existed_before and dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise


def seed_from_legacy_fleet(db: Database) -> list[dict[str, Any]]:
    """If DB has no projects yet, cleanly import repos from ~/.agents/state/fleet/registry.json."""
    if db.list_projects(include_archived=True):
        return []
    reg_path = Path.home() / ".agents" / "state" / "fleet" / "registry.json"
    if not reg_path.is_file():
        return []
    try:
        data = json.loads(reg_path.read_text())
    except Exception:
        return []
    imported: list[dict[str, Any]] = []
    for entry in data.get("projects") or []:
        root = entry.get("root")
        if not root or not Path(root).is_dir():
            continue
        pid = entry.get("project_id") or Path(root).name
        if pid.endswith("engine-fixture"):
            # Skip synthetic legacy engine-fixture test repo by default
            continue
        try:
            proj = onboard_local_project(db, path=root, name=pid.split("/")[-1])
            imported.append(proj)
        except Exception:
            pass
    return imported
