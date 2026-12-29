"""SQLite schema DDL, forward migrations, default settings, and priority SSE queue."""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any


def _parse_iso_ts(raw: str) -> float | None:
    if not raw:
        return None
    try:
        clean = raw.strip()
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        return datetime.fromisoformat(clean).timestamp()
    except Exception:
        return None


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


_COMPACT_TASK_COLS = (
    "t.id, t.project_id, t.parent_task_id, t.depends_on_json, t.title, "
    "'' AS prompt, t.mode, t.status, t.backend, t.model, t.effort, t.session_id, "
    "t.branch, t.worktree_path, t.base_commit, t.head_commit, "
    "'' AS plan_text, '' AS plan_json, '' AS summary_json, "
    "t.diff_summary, t.pr_url, t.error, t.created_by, "
    "t.created_at, t.updated_at, t.started_at, t.finished_at, "
    "t.active_seconds, t.active_since, "
    "t.input_tokens, t.output_tokens, t.cache_read_tokens, t.thinking_tokens, "
    "t.cost_usd, t.archived"
)
_ANALYTICS_TASK_COLS = (
    "t.id, t.project_id, t.parent_task_id, t.title, t.status, "
    "t.backend, t.model, t.created_by, "
    "t.created_at, t.updated_at, t.started_at, t.finished_at, "
    "t.active_seconds, t.active_since, "
    "t.input_tokens, t.output_tokens, t.cache_read_tokens, t.thinking_tokens, "
    "t.cost_usd, t.archived"
)
_ANALYTICS_ASK_COLS = (
    "a.id, a.project_id, a.title, a.status, a.backend, a.model, "
    "a.input_tokens, a.output_tokens, a.cache_read_tokens, a.thinking_tokens, "
    "a.cost_usd, a.created_by, a.created_at, a.updated_at"
)


ACTIVE_EXEC_STATUSES: frozenset[str] = frozenset(
    {"triaging", "planning", "running", "verifying", "shipping"}
)
_DROPPABLE_SSE_KINDS: frozenset[str] = frozenset({"stream.delta", "ask.delta"})


class EventQueue:
    """Bounded SSE subscriber queue that preserves state transitions over droppable delta chunks."""

    def __init__(self, maxsize: int = 256) -> None:
        self.maxsize = max(1, int(maxsize))
        self._buf: deque[dict[str, Any] | None] = deque()
        self._cond = threading.Condition()
        self._closed = False
        self._needs_resync = False
        self.evicted_non_droppable = 0

    def put_nowait(self, event: dict[str, Any] | None) -> None:
        with self._cond:
            if event is None:
                self._closed = True
                self._buf.append(None)
                self._cond.notify_all()
                return
            if self._closed:
                return
            kind = str(event.get("kind") or "")
            is_droppable = kind in _DROPPABLE_SSE_KINDS
            if len(self._buf) >= self.maxsize:
                if is_droppable:
                    return
                evicted = False
                for i, existing in enumerate(self._buf):
                    if existing is not None and str(existing.get("kind") or "") in _DROPPABLE_SSE_KINDS:
                        del self._buf[i]
                        evicted = True
                        break
                if not evicted:
                    self._buf.popleft()
                    self.evicted_non_droppable += 1
                    self._needs_resync = True
            self._buf.append(event)
            self._cond.notify()

    def get(self, timeout: float | None = None) -> dict[str, Any] | None:
        with self._cond:
            if not self._buf and not self._needs_resync:
                if self._closed:
                    return None
                if not self._cond.wait(timeout=timeout):
                    raise queue.Empty
            if self._buf and self._buf[0] is None:
                return self._buf.popleft()
            if self._needs_resync and not self._closed:
                self._needs_resync = False
                return {
                    "seq": 0,
                    "kind": "server.resync",
                    "task_id": "",
                    "project_id": "",
                    "payload": {"reason": "queue_overflow"},
                    "created_at": "",
                }
            if not self._buf:
                if self._closed:
                    return None
                raise queue.Empty
            return self._buf.popleft()

    def qsize(self) -> int:
        with self._cond:
            return len(self._buf)


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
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
    active_seconds REAL NOT NULL DEFAULT 0.0,
    active_since TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    thinking_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    archived INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);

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
CREATE INDEX IF NOT EXISTS idx_events_kind_task ON events(kind, task_id, seq DESC);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id);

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
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    thinking_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    created_by TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ask_threads_project ON ask_threads(project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_ask_threads_created ON ask_threads(created_at DESC);

CREATE TABLE IF NOT EXISTS ask_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES ask_threads(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tools_json TEXT NOT NULL DEFAULT '[]',
    duration_seconds REAL NOT NULL DEFAULT 0.0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    thinking_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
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
    "event_max_tools_per_task": 150,
    "owner_logins": [],
}


_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "tasks": [
        ("parent_task_id", "TEXT NOT NULL DEFAULT ''"),
        ("depends_on_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("plan_json", "TEXT NOT NULL DEFAULT ''"),
        ("summary_json", "TEXT NOT NULL DEFAULT ''"),
        ("archived", "INTEGER NOT NULL DEFAULT 0"),
        ("active_seconds", "REAL NOT NULL DEFAULT 0.0"),
        ("active_since", "TEXT NOT NULL DEFAULT ''"),
    ],
    "questions": [
        ("why", "TEXT NOT NULL DEFAULT ''"),
    ],
    "ask_threads": [
        ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("thinking_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("cost_usd", "REAL NOT NULL DEFAULT 0.0"),
    ],
    "ask_messages": [
        ("duration_seconds", "REAL NOT NULL DEFAULT 0.0"),
        ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("thinking_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("cost_usd", "REAL NOT NULL DEFAULT 0.0"),
    ],
    "projects": [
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
    ],
}


def init_and_migrate_schema(conn: sqlite3.Connection, now_iso: str) -> None:
    """Create schema, apply lightweight forward migrations, ensure indexes, and seed defaults."""
    conn.executescript(SCHEMA_SQL)
    for table, cols in _MIGRATIONS.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in cols:
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(parent_task_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ask_threads_created ON ask_threads(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_kind_task ON events(kind, task_id, seq DESC)")
    for key, val in DEFAULT_SETTINGS.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps(val), now_iso),
        )


def prune_events_locked(
    conn: sqlite3.Connection,
    *,
    max_total_rows: int | None = None,
    max_tool_events_per_task: int | None = None,
) -> int:
    """Per-task & age-aware event retention: cap verbose tool streams per task and prune old archived tasks first."""
    deleted = 0
    if max_total_rows is None:
        row = conn.execute("SELECT value_json FROM settings WHERE key = 'event_retention_rows'").fetchone()
        try:
            max_total_rows = int(json.loads(row["value_json"])) if row else 20000
        except Exception:
            max_total_rows = 20000
    if max_tool_events_per_task is None:
        row = conn.execute("SELECT value_json FROM settings WHERE key = 'event_max_tools_per_task'").fetchone()
        try:
            max_tool_events_per_task = int(json.loads(row["value_json"])) if row else 150
        except Exception:
            max_tool_events_per_task = 150
    max_total_rows = max(50, int(max_total_rows))
    max_tool_events_per_task = max(1, int(max_tool_events_per_task))

    # 1. Cap verbose `stream.tool` rows per task so no single noisy task wipes fleet history.
    noisy_tasks = conn.execute(
        """
        SELECT task_id FROM events
        WHERE kind = 'stream.tool' AND task_id != ''
        GROUP BY task_id
        HAVING COUNT(*) > ?
        """,
        (max_tool_events_per_task,),
    ).fetchall()
    for r in noisy_tasks:
        tid = r["task_id"]
        cur = conn.execute(
            """
            DELETE FROM events
            WHERE task_id = ? AND kind = 'stream.tool'
              AND seq NOT IN (
                  SELECT seq FROM events
                  WHERE task_id = ? AND kind = 'stream.tool'
                  ORDER BY seq DESC
                  LIMIT ?
              )
            """,
            (tid, tid, max_tool_events_per_task),
        )
        deleted += max(0, cur.rowcount)

    # 2. If total rows still exceed the cap, prune verbose tool streams of archived/old completed tasks first.
    total_row = conn.execute("SELECT COUNT(*) AS cnt FROM events").fetchone()
    total = int(total_row["cnt"]) if total_row else 0
    if total <= max_total_rows:
        return deleted

    excess = total - max_total_rows
    recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    # Pass 2a: stream.tool rows from archived or completed tasks older than 7 days (oldest first)
    cur = conn.execute(
        """
        DELETE FROM events
        WHERE seq IN (
            SELECT e.seq FROM events e
            LEFT JOIN tasks t ON t.id = e.task_id
            WHERE e.kind = 'stream.tool'
              AND (
                  t.id IS NULL
                  OR t.archived = 1
                  OR (t.status IN ('shipped', 'failed', 'stopped') AND t.updated_at < ?)
              )
            ORDER BY COALESCE(t.archived, 1) DESC, COALESCE(t.updated_at, e.created_at) ASC, e.seq ASC
            LIMIT ?
        )
        """,
        (recent_cutoff, excess),
    )
    deleted += max(0, cur.rowcount)
    total -= max(0, cur.rowcount)
    if total <= max_total_rows:
        return deleted

    # Pass 2b: stream.tool rows from any archived or completed task (oldest tasks first)
    excess = total - max_total_rows
    cur = conn.execute(
        """
        DELETE FROM events
        WHERE seq IN (
            SELECT e.seq FROM events e
            LEFT JOIN tasks t ON t.id = e.task_id
            WHERE e.kind = 'stream.tool'
              AND (t.id IS NULL OR t.archived = 1 OR t.status IN ('shipped', 'failed', 'stopped'))
            ORDER BY COALESCE(t.archived, 1) DESC, COALESCE(t.updated_at, e.created_at) ASC, e.seq ASC
            LIMIT ?
        )
        """,
        (excess,),
    )
    deleted += max(0, cur.rowcount)
    total -= max(0, cur.rowcount)
    if total <= max_total_rows:
        return deleted

    # Pass 2c: remaining oldest events from archived/old tasks first, then global oldest as safety ceiling
    excess = total - max_total_rows
    cur = conn.execute(
        """
        DELETE FROM events
        WHERE seq IN (
            SELECT e.seq FROM events e
            LEFT JOIN tasks t ON t.id = e.task_id
            ORDER BY
                CASE
                    WHEN t.id IS NULL THEN 0
                    WHEN t.archived = 1 THEN 1
                    WHEN t.status IN ('shipped', 'failed', 'stopped') THEN 2
                    ELSE 3
                END ASC,
                CASE WHEN e.kind = 'stream.tool' THEN 0 ELSE 1 END ASC,
                e.seq ASC
            LIMIT ?
        )
        """,
        (excess,),
    )
    deleted += max(0, cur.rowcount)
    return deleted
