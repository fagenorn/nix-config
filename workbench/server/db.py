"""SQLite WAL state store — single source of truth for Workbench."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}{raw}" if prefix else raw


def parse_depends_on(raw: Any) -> list[str]:
    """Normalize a task's prerequisite task IDs from a JSON string or sequence."""
    items: Any = raw
    if isinstance(raw, str):
        raw_s = raw.strip()
        if not raw_s:
            return []
        try:
            items = json.loads(raw_s)
        except Exception:
            return []
    if not isinstance(items, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        tid = str(it or "").strip()
        if tid and tid not in seen:
            seen.add(tid)
            out.append(tid)
    return out


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    repo_slug TEXT NOT NULL DEFAULT '',
    default_branch TEXT NOT NULL DEFAULT 'main',
    stack TEXT NOT NULL DEFAULT '',
    verify_cmd TEXT NOT NULL DEFAULT '',
    deploy_cmd TEXT NOT NULL DEFAULT '',
    ship_mode TEXT NOT NULL DEFAULT 'auto_merge',
    release_branch TEXT NOT NULL DEFAULT '',
    release_mode TEXT NOT NULL DEFAULT 'none',
    release_status TEXT NOT NULL DEFAULT '',
    release_pr_url TEXT NOT NULL DEFAULT '',
    release_pending_count INTEGER NOT NULL DEFAULT 0,
    release_last_commit TEXT NOT NULL DEFAULT '',
    release_last_at TEXT NOT NULL DEFAULT '',
    release_error TEXT NOT NULL DEFAULT '',
    release_detail TEXT NOT NULL DEFAULT '',
    release_started_at TEXT NOT NULL DEFAULT '',
    default_backend TEXT NOT NULL DEFAULT '',
    default_model TEXT NOT NULL DEFAULT '',
    default_effort TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    parent_task_id TEXT NOT NULL DEFAULT '',
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'ship',
    status TEXT NOT NULL DEFAULT 'queued',
    backend TEXT NOT NULL DEFAULT 'agy',
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    worktree_path TEXT NOT NULL DEFAULT '',
    base_commit TEXT NOT NULL DEFAULT '',
    head_commit TEXT NOT NULL DEFAULT '',
    plan_text TEXT NOT NULL DEFAULT '',
    plan_json TEXT NOT NULL DEFAULT '',
    summary_json TEXT NOT NULL DEFAULT '',
    diff_summary TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    thinking_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    archived INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id, created_at ASC);

CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    prompt TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    recommended TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    answered_by TEXT NOT NULL DEFAULT '',
    answered_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_questions_task ON questions(task_id, created_at ASC);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL DEFAULT '',
    project_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, seq DESC);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learnings (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL DEFAULT '',
    rule TEXT NOT NULL,
    commit_sha TEXT NOT NULL DEFAULT '',
    source_task_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_learnings_project ON learnings(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS ask_threads (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    backend TEXT NOT NULL DEFAULT 'agy',
    model TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ask_threads_project ON ask_threads(project_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS ask_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES ask_threads(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tools_json TEXT NOT NULL DEFAULT '[]',
    duration_seconds REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ask_messages_thread ON ask_messages(thread_id, created_at ASC);

CREATE TABLE IF NOT EXISTS verify_proofs (
    project_id TEXT NOT NULL,
    tree_sha TEXT NOT NULL,
    verify_cmd TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    PRIMARY KEY (project_id, tree_sha, verify_cmd)
);
"""


DEFAULT_SETTINGS: dict[str, Any] = {
    "default_backend": "agy",
    "default_model": "",
    "default_effort": "high",
    "max_parallel_tasks": 6,
    "auto_clarify": True,
    "auto_decompose": True,
    "event_retention_rows": 20000,
}


class Database:
    """Thread-safe SQLite WAL store with an in-process event bus for SSE."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            # Lightweight forward migrations for existing DBs
            tcols = {r[1] for r in self._conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "parent_task_id" not in tcols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN parent_task_id TEXT NOT NULL DEFAULT ''")
            if "depends_on_json" not in tcols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN depends_on_json TEXT NOT NULL DEFAULT '[]'")
            if "plan_json" not in tcols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN plan_json TEXT NOT NULL DEFAULT ''")
            if "summary_json" not in tcols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN summary_json TEXT NOT NULL DEFAULT ''")
            if "archived" not in tcols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            qcols = {r[1] for r in self._conn.execute("PRAGMA table_info(questions)").fetchall()}
            if "why" not in qcols:
                self._conn.execute("ALTER TABLE questions ADD COLUMN why TEXT NOT NULL DEFAULT ''")
            amcols = {r[1] for r in self._conn.execute("PRAGMA table_info(ask_messages)").fetchall()}
            if "duration_seconds" not in amcols:
                self._conn.execute("ALTER TABLE ask_messages ADD COLUMN duration_seconds REAL NOT NULL DEFAULT 0.0")
            pcols = {r[1] for r in self._conn.execute("PRAGMA table_info(projects)").fetchall()}
            for col, ddl in [
                ("release_branch", "TEXT NOT NULL DEFAULT ''"),
                ("release_mode", "TEXT NOT NULL DEFAULT 'none'"),
                ("release_status", "TEXT NOT NULL DEFAULT ''"),
                ("release_pr_url", "TEXT NOT NULL DEFAULT ''"),
                ("release_pending_count", "INTEGER NOT NULL DEFAULT 0"),
                ("release_last_commit", "TEXT NOT NULL DEFAULT ''"),
                ("release_last_at", "TEXT NOT NULL DEFAULT ''"),
                ("release_error", "TEXT NOT NULL DEFAULT ''"),
                ("release_detail", "TEXT NOT NULL DEFAULT ''"),
                ("release_started_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col not in pcols:
                    self._conn.execute(f"ALTER TABLE projects ADD COLUMN {col} {ddl}")
            now = utcnow()
            for key, val in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(val), now),
                )
        self._subscribers_lock = threading.Lock()
        self._subscribers: list[Any] = []

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self.tx() as conn:
            cur = conn.execute(sql, params)
            return cur.rowcount

    # --- SSE Pub/Sub ---

    def subscribe(self, q: Any) -> None:
        with self._subscribers_lock:
            self._subscribers.append(q)

    def unsubscribe(self, q: Any) -> None:
        with self._subscribers_lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    def broadcast(self, event: dict[str, Any]) -> None:
        with self._subscribers_lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(event)
            except Exception:
                pass

    def emit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        task_id: str = "",
        project_id: str = "",
        persist: bool = True,
    ) -> dict[str, Any]:
        now = utcnow()
        seq = 0
        if persist:
            with self.tx() as conn:
                cur = conn.execute(
                    "INSERT INTO events (task_id, project_id, kind, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                    (task_id, project_id, kind, json.dumps(payload), now),
                )
                seq = int(cur.lastrowid or 0)
                if seq % 500 == 0:
                    limit = int(self.get_setting("event_retention_rows", 20000))
                    conn.execute(
                        "DELETE FROM events WHERE seq <= (SELECT COALESCE(MAX(seq), 0) - ? FROM events)",
                        (limit,),
                    )
        ev = {
            "seq": seq,
            "kind": kind,
            "task_id": task_id,
            "project_id": project_id,
            "payload": payload,
            "created_at": now,
        }
        self.broadcast(ev)
        return ev

    # --- Settings ---

    def get_settings(self) -> dict[str, Any]:
        rows = self.query_all("SELECT key, value_json FROM settings")
        out = dict(DEFAULT_SETTINGS)
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value_json"])
            except Exception:
                pass
        return out

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.query_one("SELECT value_json FROM settings WHERE key = ?", (key,))
        if not row:
            return DEFAULT_SETTINGS.get(key, default)
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        now = utcnow()
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, json.dumps(value), now),
            )
        self.emit("settings.updated", {"key": key, "value": value}, persist=False)

    # --- Projects ---

    def list_projects(self, include_archived: bool = False) -> list[dict[str, Any]]:
        where = "" if include_archived else "WHERE p.archived = 0"
        rows = self.query_all(
            f"""
            SELECT p.*,
                (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.status IN ('queued','triaging','planning','swarming','running','verifying','watching_ci','shipping')) AS active_count,
                (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.status IN ('needs_input','awaiting_approval')) AS needs_you_count,
                (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id AND t.status = 'ready' AND t.archived = 0) AS ready_count,
                (SELECT COUNT(*) FROM tasks t WHERE t.project_id = p.id) AS total_tasks
            FROM projects p
            {where}
            ORDER BY p.updated_at DESC, p.name ASC
            """
        )
        return rows

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM projects WHERE id = ?", (project_id,))

    def get_project_by_path(self, path: str) -> dict[str, Any] | None:
        norm = str(Path(path).expanduser().resolve())
        return self.query_one("SELECT * FROM projects WHERE path = ?", (norm,))

    def create_project(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow()
        pid = data.get("id") or new_id("proj_")
        norm_path = str(Path(data["path"]).expanduser().resolve())
        row = {
            "id": pid,
            "name": data["name"],
            "path": norm_path,
            "repo_slug": data.get("repo_slug", ""),
            "default_branch": data.get("default_branch", "main"),
            "stack": data.get("stack", ""),
            "verify_cmd": data.get("verify_cmd", ""),
            "deploy_cmd": data.get("deploy_cmd", ""),
            "ship_mode": data.get("ship_mode", "auto_merge"),
            "release_branch": data.get("release_branch", ""),
            "release_mode": data.get("release_mode", "none"),
            "release_last_commit": data.get("release_last_commit", ""),
            "default_backend": data.get("default_backend", ""),
            "default_model": data.get("default_model", ""),
            "default_effort": data.get("default_effort", ""),
            "instructions": data.get("instructions", ""),
            "archived": 0,
            "created_at": now,
            "updated_at": now,
        }
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    id, name, path, repo_slug, default_branch, stack, verify_cmd, deploy_cmd,
                    ship_mode, release_branch, release_mode, release_last_commit, default_backend, default_model,
                    default_effort, instructions, archived, created_at, updated_at
                ) VALUES (
                    :id, :name, :path, :repo_slug, :default_branch, :stack, :verify_cmd, :deploy_cmd,
                    :ship_mode, :release_branch, :release_mode, :release_last_commit, :default_backend, :default_model,
                    :default_effort, :instructions, :archived, :created_at, :updated_at
                )
                """,
                row,
            )
        self.emit("project.created", {"project": row}, project_id=pid)
        return self.get_project(pid) or row

    def update_project(self, project_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name",
            "repo_slug",
            "default_branch",
            "stack",
            "verify_cmd",
            "deploy_cmd",
            "ship_mode",
            "release_branch",
            "release_mode",
            "release_status",
            "release_pr_url",
            "release_pending_count",
            "release_last_commit",
            "release_last_at",
            "release_error",
            "release_detail",
            "release_started_at",
            "default_backend",
            "default_model",
            "default_effort",
            "instructions",
            "archived",
        }
        fields = {k: v for k, v in patch.items() if k in allowed}
        if not fields:
            return self.get_project(project_id)
        fields["updated_at"] = utcnow()
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [project_id]
        with self.tx() as conn:
            conn.execute(f"UPDATE projects SET {sets} WHERE id = ?", tuple(vals))
        proj = self.get_project(project_id)
        if proj:
            self.emit("project.updated", {"project": proj}, project_id=project_id)
        return proj

    def delete_project(self, project_id: str) -> bool:
        n = self.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        if n:
            self.emit("project.deleted", {"project_id": project_id}, project_id=project_id)
        return n > 0

    def count_active_tasks(self) -> int:
        row = self.query_one(
            "SELECT COUNT(*) AS cnt FROM tasks WHERE status IN ('queued','triaging','planning','swarming','running','verifying','watching_ci','shipping')"
        )
        return int(row["cnt"]) if row else 0

    def count_shipping_tasks(self) -> int:
        row = self.query_one("SELECT COUNT(*) AS cnt FROM tasks WHERE status = 'shipping'")
        return int(row["cnt"]) if row else 0

    # --- Tasks ---

    def list_tasks(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        include_archived: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if project_id:
            clauses.append("t.project_id = ?")
            params.append(project_id)
        if status:
            clauses.append("t.status = ?")
            params.append(status)
        if not include_archived:
            clauses.append("t.archived = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self.query_all(
            f"""
            SELECT t.*, p.name AS project_name, p.repo_slug AS project_repo_slug,
                (SELECT COUNT(*) FROM questions q WHERE q.task_id = t.id AND q.answer = '') AS open_questions
            FROM tasks t
            JOIN projects p ON p.id = t.project_id
            {where}
            ORDER BY
                t.archived ASC,
                CASE t.status
                    WHEN 'needs_input' THEN 0
                    WHEN 'awaiting_approval' THEN 1
                    WHEN 'running' THEN 2
                    WHEN 'verifying' THEN 3
                    WHEN 'triaging' THEN 4
                    WHEN 'planning' THEN 5
                    WHEN 'shipping' THEN 6
                    WHEN 'queued' THEN 7
                    WHEN 'ready' THEN 8
                    WHEN 'failed' THEN 9
                    ELSE 10
                END ASC,
                t.updated_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return rows

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self.query_one(
            """
            SELECT t.*, p.name AS project_name, p.path AS project_path,
                   p.repo_slug AS project_repo_slug, p.default_branch AS project_default_branch,
                   p.verify_cmd AS project_verify_cmd, p.deploy_cmd AS project_deploy_cmd,
                   p.ship_mode AS project_ship_mode
            FROM tasks t
            JOIN projects p ON p.id = t.project_id
            WHERE t.id = ?
            """,
            (task_id,),
        )

    def create_task(
        self,
        *,
        project_id: str,
        prompt: str,
        title: str = "",
        mode: str = "ship",
        backend: str = "",
        model: str = "",
        effort: str = "",
        created_by: str = "owner",
        attachment_ids: list[str] | None = None,
        parent_task_id: str = "",
        depends_on: list[str] | None = None,
    ) -> dict[str, Any]:
        now = utcnow()
        tid = new_id("task_")
        clean_title = title.strip() or prompt.strip().splitlines()[0][:80]
        dep_ids = parse_depends_on(depends_on or [])
        row = {
            "id": tid,
            "project_id": project_id,
            "parent_task_id": parent_task_id,
            "depends_on_json": json.dumps(dep_ids),
            "title": clean_title,
            "prompt": prompt.strip(),
            "mode": mode if mode in ("ship", "plan", "swarm") else "ship",
            "status": "queued",
            "backend": backend or self.get_setting("default_backend", "agy"),
            "model": model,
            "effort": effort,
            "created_by": created_by,
            "created_at": now,
            "updated_at": now,
        }
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, project_id, parent_task_id, depends_on_json, title, prompt, mode, status, backend, model, effort,
                    created_by, created_at, updated_at
                ) VALUES (
                    :id, :project_id, :parent_task_id, :depends_on_json, :title, :prompt, :mode, :status, :backend, :model, :effort,
                    :created_by, :created_at, :updated_at
                )
                """,
                row,
            )
            conn.execute(
                "INSERT INTO messages (id, task_id, role, author, content, metadata_json, created_at) VALUES (?, ?, 'user', ?, ?, '{}', ?)",
                (new_id("msg_"), tid, created_by, prompt.strip(), now),
            )
            for aid in attachment_ids or []:
                existing_att = conn.execute("SELECT * FROM attachments WHERE id = ?", (aid,)).fetchone()
                if not existing_att:
                    continue
                if not (existing_att["task_id"] or "").strip():
                    conn.execute("UPDATE attachments SET task_id = ? WHERE id = ?", (tid, aid))
                elif existing_att["task_id"] != tid:
                    conn.execute(
                        "INSERT INTO attachments (id, task_id, filename, mime, path, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            new_id("att_"),
                            tid,
                            existing_att["filename"],
                            existing_att["mime"],
                            existing_att["path"],
                            existing_att["size_bytes"],
                            now,
                        ),
                    )
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
        task = self.get_task(tid) or row
        self.emit("task.created", {"task": task}, task_id=tid, project_id=project_id)
        return task

    def list_child_tasks(self, parent_task_id: str) -> list[dict[str, Any]]:
        return self.query_all(
            "SELECT * FROM tasks WHERE parent_task_id = ? ORDER BY created_at ASC",
            (parent_task_id,),
        )

    def list_dependent_tasks(self, prereq_task_id: str) -> list[dict[str, Any]]:
        """Return tasks whose depends_on_json includes prereq_task_id."""
        pid = (prereq_task_id or "").strip()
        if not pid:
            return []
        candidates = self.query_all(
            "SELECT * FROM tasks WHERE depends_on_json != '[]' AND depends_on_json LIKE ? ORDER BY created_at ASC",
            (f"%{pid}%",),
        )
        return [r for r in candidates if pid in parse_depends_on(r.get("depends_on_json"))]

    def record_verify_proof(self, project_id: str, tree_sha: str, verify_cmd: str) -> None:
        norm_cmd = " ".join((verify_cmd or "").split())
        sha = (tree_sha or "").strip()
        if not project_id or not sha or not norm_cmd:
            return
        now = utcnow()
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO verify_proofs (project_id, tree_sha, verify_cmd, verified_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(project_id, tree_sha, verify_cmd) DO UPDATE SET verified_at = excluded.verified_at
                """,
                (project_id, sha, norm_cmd, now),
            )
            conn.execute(
                """
                DELETE FROM verify_proofs
                WHERE rowid NOT IN (
                    SELECT rowid FROM verify_proofs ORDER BY verified_at DESC LIMIT 500
                )
                """
            )

    def has_verify_proof(self, project_id: str, tree_sha: str, verify_cmd: str) -> bool:
        norm_cmd = " ".join((verify_cmd or "").split())
        sha = (tree_sha or "").strip()
        if not project_id or not sha or not norm_cmd:
            return False
        row = self.query_one(
            "SELECT 1 AS ok FROM verify_proofs WHERE project_id = ? AND tree_sha = ? AND verify_cmd = ?",
            (project_id, sha, norm_cmd),
        )
        return row is not None

    def update_task(
        self,
        task_id: str,
        patch: dict[str, Any],
        *,
        emit_event: bool = True,
        touch_updated_at: bool = True,
    ) -> dict[str, Any] | None:
        allowed = {
            "title",
            "mode",
            "status",
            "depends_on_json",
            "backend",
            "model",
            "effort",
            "session_id",
            "branch",
            "worktree_path",
            "base_commit",
            "head_commit",
            "plan_text",
            "plan_json",
            "summary_json",
            "diff_summary",
            "pr_url",
            "error",
            "started_at",
            "finished_at",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "thinking_tokens",
            "cost_usd",
            "archived",
        }
        fields = {k: v for k, v in patch.items() if k in allowed}
        if not fields:
            return self.get_task(task_id)
        if touch_updated_at:
            fields["updated_at"] = utcnow()
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [task_id]
        with self.tx() as conn:
            conn.execute(f"UPDATE tasks SET {sets} WHERE id = ?", tuple(vals))
        task = self.get_task(task_id)
        if task and emit_event:
            self.emit("task.updated", {"task": task}, task_id=task_id, project_id=task["project_id"])
        return task

    def archive_completed_tasks(
        self,
        *,
        project_id: str | None = None,
        older_than_hours: float | None = None,
        keep_recent: int = 0,
    ) -> list[str]:
        """Archive non-archived published (shipped) tasks without deleting analytics history."""
        clauses = ["status = 'shipped'", "archived = 0"]
        params: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        rows = self.query_all(
            f"""
            SELECT id, project_id, parent_task_id, finished_at, updated_at, created_at
            FROM tasks
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(NULLIF(finished_at, ''), updated_at) DESC
            """,
            tuple(params),
        )
        if not rows:
            return []

        has_age_rule = older_than_hours is not None and older_than_hours > 0
        has_keep_rule = keep_recent is not None and keep_recent > 0
        now_ts = datetime.now(timezone.utc).timestamp()

        def _is_older(r: dict[str, Any]) -> bool:
            if not has_age_rule:
                return False
            raw = r.get("finished_at") or r.get("updated_at") or r.get("created_at") or ""
            if not raw:
                return False
            try:
                clean = raw.strip()
                if clean.endswith("Z"):
                    clean = clean[:-1] + "+00:00"
                ts = datetime.fromisoformat(clean).timestamp()
                return (now_ts - ts) > (float(older_than_hours or 0) * 3600.0)
            except Exception:
                return False

        top_level = [r for r in rows if not r.get("parent_task_id")]
        children_by_parent: dict[str, list[dict[str, Any]]] = {}
        orphan_children: list[dict[str, Any]] = []
        top_ids = {r["id"] for r in top_level}
        for r in rows:
            pid = r.get("parent_task_id") or ""
            if pid:
                if pid in top_ids:
                    children_by_parent.setdefault(pid, []).append(r)
                else:
                    orphan_children.append(r)

        to_archive: list[dict[str, Any]] = []
        for idx, r in enumerate(top_level):
            if not has_age_rule and not has_keep_rule:
                match = True
            else:
                match = (has_keep_rule and idx >= int(keep_recent)) or _is_older(r)
            if match:
                to_archive.append(r)
                to_archive.extend(children_by_parent.get(r["id"], []))

        for r in orphan_children:
            if (not has_age_rule and not has_keep_rule) or _is_older(r):
                to_archive.append(r)

        ids = [r["id"] for r in to_archive]
        if not ids:
            return []

        placeholders = ", ".join("?" for _ in ids)
        with self.tx() as conn:
            conn.execute(f"UPDATE tasks SET archived = 1 WHERE id IN ({placeholders})", tuple(ids))
        self.emit(
            "task.updated",
            {"archived_ids": ids, "archived_count": len(ids)},
            project_id=project_id or "",
            persist=False,
        )
        return ids

    def add_usage(
        self,
        task_id: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        thinking_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        with self.tx() as conn:
            conn.execute(
                """
                UPDATE tasks SET
                    input_tokens = input_tokens + ?,
                    output_tokens = output_tokens + ?,
                    cache_read_tokens = cache_read_tokens + ?,
                    thinking_tokens = thinking_tokens + ?,
                    cost_usd = cost_usd + ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (input_tokens, output_tokens, cache_read_tokens, thinking_tokens, cost_usd, utcnow(), task_id),
            )

    def delete_task(self, task_id: str) -> bool:
        task = self.get_task(task_id)
        if not task:
            return False
        self.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        self.emit("task.deleted", {"task_id": task_id}, task_id=task_id, project_id=task["project_id"])
        return True

    # --- Messages ---

    def add_message(
        self,
        task_id: str,
        role: str,
        content: str,
        *,
        author: str = "",
        metadata: dict[str, Any] | None = None,
        project_id: str = "",
    ) -> dict[str, Any]:
        now = utcnow()
        mid = new_id("msg_")
        meta_json = json.dumps(metadata or {})
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO messages (id, task_id, role, author, content, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, task_id, role, author, content, meta_json, now),
            )
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now, task_id))
        msg = {
            "id": mid,
            "task_id": task_id,
            "role": role,
            "author": author,
            "content": content,
            "metadata": metadata or {},
            "created_at": now,
        }
        self.emit("message.created", {"message": msg}, task_id=task_id, project_id=project_id)
        return msg

    def list_messages(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.query_all(
            "SELECT * FROM messages WHERE task_id = ? ORDER BY created_at ASC",
            (task_id,),
        )
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["metadata"] = json.loads(item.pop("metadata_json", "{}"))
            except Exception:
                item["metadata"] = {}
            out.append(item)
        return out

    # --- Questions ---

    def add_questions(self, task_id: str, questions: list[dict[str, Any]], *, project_id: str = "") -> list[dict[str, Any]]:
        now = utcnow()
        created: list[dict[str, Any]] = []
        with self.tx() as conn:
            for q in questions:
                qid = new_id("q_")
                prompt = str(q.get("question") or q.get("prompt") or "").strip()
                if not prompt:
                    continue
                opts = q.get("options") or []
                if not isinstance(opts, list):
                    opts = []
                rec = str(q.get("recommended") or "")
                why = str(q.get("why") or "").strip()
                conn.execute(
                    "INSERT INTO questions (id, task_id, prompt, options_json, recommended, why, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (qid, task_id, prompt, json.dumps(opts), rec, why, now),
                )
                created.append(
                    {
                        "id": qid,
                        "task_id": task_id,
                        "prompt": prompt,
                        "options": opts,
                        "recommended": rec,
                        "why": why,
                        "answer": "",
                        "answered_by": "",
                        "answered_at": "",
                        "created_at": now,
                    }
                )
        if created:
            self.emit("questions.created", {"questions": created}, task_id=task_id, project_id=project_id)
        return created

    def list_questions(self, task_id: str | None = None, only_open: bool = False) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if task_id:
            clauses.append("q.task_id = ?")
            params.append(task_id)
        if only_open:
            clauses.append("q.answer = ''")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.query_all(
            f"""
            SELECT q.*, t.title AS task_title, t.project_id, p.name AS project_name
            FROM questions q
            JOIN tasks t ON t.id = q.task_id
            JOIN projects p ON p.id = t.project_id
            {where}
            ORDER BY q.created_at ASC
            """,
            tuple(params),
        )
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["options"] = json.loads(item.pop("options_json", "[]"))
            except Exception:
                item["options"] = []
            out.append(item)
        return out

    def answer_question(self, question_id: str, answer: str, *, answered_by: str = "owner") -> dict[str, Any] | None:
        now = utcnow()
        with self.tx() as conn:
            conn.execute(
                "UPDATE questions SET answer = ?, answered_by = ?, answered_at = ? WHERE id = ?",
                (answer.strip(), answered_by, now, question_id),
            )
        row = self.query_one(
            """
            SELECT q.*, t.project_id FROM questions q
            JOIN tasks t ON t.id = q.task_id
            WHERE q.id = ?
            """,
            (question_id,),
        )
        if not row:
            return None
        item = dict(row)
        try:
            item["options"] = json.loads(item.pop("options_json", "[]"))
        except Exception:
            item["options"] = []
        self.emit(
            "question.answered",
            {"question": item},
            task_id=item["task_id"],
            project_id=item["project_id"],
        )
        return item

    # --- Attachments ---

    def save_attachment(
        self,
        *,
        attachments_dir: Path,
        filename: str,
        mime: str,
        data: bytes,
        task_id: str = "",
    ) -> dict[str, Any]:
        attachments_dir.mkdir(parents=True, exist_ok=True)
        aid = new_id("att_")
        safe_ext = Path(filename).suffix[:12] or ".bin"
        dest = attachments_dir / f"{aid}{safe_ext}"
        dest.write_bytes(data)
        now = utcnow()
        row = {
            "id": aid,
            "task_id": task_id,
            "filename": os.path.basename(filename) or f"{aid}{safe_ext}",
            "mime": mime or "application/octet-stream",
            "path": str(dest),
            "size_bytes": len(data),
            "created_at": now,
        }
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO attachments (id, task_id, filename, mime, path, size_bytes, created_at) VALUES (:id, :task_id, :filename, :mime, :path, :size_bytes, :created_at)",
                row,
            )
        return row

    def list_attachments(self, task_id: str) -> list[dict[str, Any]]:
        return self.query_all("SELECT * FROM attachments WHERE task_id = ? ORDER BY created_at ASC", (task_id,))

    def get_attachment(self, attachment_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM attachments WHERE id = ?", (attachment_id,))

    # --- Continual Learnings (Project & Global) ---

    def add_learning(
        self,
        *,
        rule: str,
        project_id: str = "",
        commit_sha: str = "",
        source_task_id: str = "",
    ) -> dict[str, Any] | None:
        clean = " ".join((rule or "").strip().split())[:400]
        if not clean:
            return None
        existing = self.query_one(
            "SELECT * FROM learnings WHERE project_id = ? AND lower(rule) = lower(?)",
            (project_id, clean),
        )
        if existing:
            return existing
        row = {
            "id": new_id("lrn_"),
            "project_id": project_id,
            "rule": clean,
            "commit_sha": (commit_sha or "")[:12],
            "source_task_id": source_task_id,
            "created_at": utcnow(),
        }
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO learnings (id, project_id, rule, commit_sha, source_task_id, created_at)
                VALUES (:id, :project_id, :rule, :commit_sha, :source_task_id, :created_at)
                """,
                row,
            )
        self.emit("learning.added", row, task_id=source_task_id, project_id=project_id, persist=False)
        return row

    def list_learnings(self, *, project_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        if project_id is None:
            return self.query_all("SELECT * FROM learnings ORDER BY created_at DESC LIMIT ?", (limit,))
        return self.query_all(
            "SELECT * FROM learnings WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
            (project_id, limit),
        )

    def delete_learning(self, learning_id: str) -> bool:
        return self.execute("DELETE FROM learnings WHERE id = ?", (learning_id,)) > 0

    # --- Quick Ask (Read-Only Q&A — strictly isolated from tasks) ---

    def create_ask_thread(
        self,
        *,
        project_id: str,
        question: str,
        backend: str = "",
        model: str = "",
        created_by: str = "owner",
    ) -> dict[str, Any]:
        now = utcnow()
        tid = new_id("ask_")
        clean_q = question.strip()
        title = clean_q.splitlines()[0][:100] if clean_q else "Quick Ask"
        row = {
            "id": tid,
            "project_id": project_id,
            "title": title,
            "status": "running",
            "backend": backend or self.get_setting("default_backend", "agy"),
            "model": model,
            "session_id": "",
            "error": "",
            "created_by": created_by,
            "created_at": now,
            "updated_at": now,
        }
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO ask_threads (
                    id, project_id, title, status, backend, model, session_id, error, created_by, created_at, updated_at
                ) VALUES (
                    :id, :project_id, :title, :status, :backend, :model, :session_id, :error, :created_by, :created_at, :updated_at
                )
                """,
                row,
            )
            conn.execute(
                "INSERT INTO ask_messages (id, thread_id, role, content, tools_json, created_at) VALUES (?, ?, 'user', ?, '[]', ?)",
                (new_id("amsg_"), tid, clean_q, now),
            )
        return self.get_ask_thread(tid, include_messages=True) or row

    def list_ask_messages(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self.query_all(
            "SELECT * FROM ask_messages WHERE thread_id = ? ORDER BY created_at ASC",
            (thread_id,),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            try:
                item["tools"] = json.loads(item.pop("tools_json", "[]"))
            except Exception:
                item["tools"] = []
            out.append(item)
        return out

    def get_ask_thread(self, thread_id: str, *, include_messages: bool = True) -> dict[str, Any] | None:
        row = self.query_one(
            """
            SELECT a.*, p.name AS project_name, p.path AS project_path, p.stack AS project_stack
            FROM ask_threads a
            JOIN projects p ON p.id = a.project_id
            WHERE a.id = ?
            """,
            (thread_id,),
        )
        if not row:
            return None
        if include_messages:
            row["messages"] = self.list_ask_messages(thread_id)
        return row

    def list_ask_threads(self, *, project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if project_id:
            clauses.append("a.project_id = ?")
            params.append(project_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        return self.query_all(
            f"""
            SELECT a.*, p.name AS project_name,
                (SELECT COUNT(*) FROM ask_messages m WHERE m.thread_id = a.id) AS message_count,
                (SELECT m.content FROM ask_messages m WHERE m.thread_id = a.id AND m.role = 'assistant' ORDER BY m.created_at DESC LIMIT 1) AS last_answer
            FROM ask_threads a
            JOIN projects p ON p.id = a.project_id
            {where}
            ORDER BY a.updated_at DESC
            LIMIT ?
            """,
            tuple(params),
        )

    def update_ask_thread(self, thread_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"title", "status", "backend", "model", "session_id", "error"}
        fields = {k: v for k, v in patch.items() if k in allowed}
        if not fields:
            return self.get_ask_thread(thread_id, include_messages=False)
        fields["updated_at"] = utcnow()
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [thread_id]
        with self.tx() as conn:
            conn.execute(f"UPDATE ask_threads SET {sets} WHERE id = ?", tuple(vals))
        return self.get_ask_thread(thread_id, include_messages=False)

    def add_ask_message(
        self,
        thread_id: str,
        role: str,
        content: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        duration_seconds: float = 0.0,
    ) -> dict[str, Any]:
        now = utcnow()
        mid = new_id("amsg_")
        clean_tools = tools or []
        dur = round(max(0.0, float(duration_seconds or 0.0)), 2)
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO ask_messages (id, thread_id, role, content, tools_json, duration_seconds, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, thread_id, role, content, json.dumps(clean_tools), dur, now),
            )
            conn.execute("UPDATE ask_threads SET updated_at = ? WHERE id = ?", (now, thread_id))
        return {
            "id": mid,
            "thread_id": thread_id,
            "role": role,
            "content": content,
            "tools": clean_tools,
            "duration_seconds": dur,
            "created_at": now,
        }

    def delete_ask_thread(self, thread_id: str) -> bool:
        row = self.get_ask_thread(thread_id, include_messages=False)
        if not row:
            return False
        n = self.execute("DELETE FROM ask_threads WHERE id = ?", (thread_id,))
        if n:
            self.emit("ask.deleted", {"thread_id": thread_id}, project_id=row["project_id"], persist=False)
        return n > 0

    # --- Recent Events ---

    def list_events(self, *, task_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if task_id:
            rows = self.query_all(
                "SELECT * FROM events WHERE task_id = ? ORDER BY seq DESC LIMIT ?",
                (task_id, limit),
            )
        else:
            rows = self.query_all("SELECT * FROM events ORDER BY seq DESC LIMIT ?", (limit,))
        rows.reverse()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["payload"] = json.loads(item.pop("payload_json", "{}"))
            except Exception:
                item["payload"] = {}
            out.append(item)
        return out
