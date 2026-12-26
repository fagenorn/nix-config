"""SQLite schema DDL, forward migrations, default settings, and priority SSE queue."""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
from collections import deque
from typing import Any


ACTIVE_EXEC_STATUSES: frozenset[str] = frozenset(
    {"triaging", "planning", "running", "verifying", "shipping"}
)
_DROPPABLE_SSE_KINDS: frozenset[str] = frozenset({"stream.delta", "ask.delta"})


class EventQueue:
    """Bounded SSE subscriber queue that preserves state transitions over droppable delta chunks."""

    def __init__(self, maxsize: int = 256) -> None:
        self.maxsize = max(1, int(maxsize))
        self._buf: deque[dict[str, Any]] = deque()
        self._cond = threading.Condition()

    def put_nowait(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        is_droppable = kind in _DROPPABLE_SSE_KINDS
        with self._cond:
            if len(self._buf) >= self.maxsize:
                if is_droppable:
                    return
                evicted = False
                for i, existing in enumerate(self._buf):
                    if str(existing.get("kind") or "") in _DROPPABLE_SSE_KINDS:
                        del self._buf[i]
                        evicted = True
                        break
                if not evicted:
                    self._buf.popleft()
            self._buf.append(event)
            self._cond.notify()

    def get(self, timeout: float | None = None) -> dict[str, Any]:
        with self._cond:
            if not self._buf:
                if not self._cond.wait(timeout=timeout):
                    raise queue.Empty
            if not self._buf:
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
    conn.execute("CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id)")
    for key, val in DEFAULT_SETTINGS.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps(val), now_iso),
        )
