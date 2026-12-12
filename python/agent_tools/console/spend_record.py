"""The spend record (#2619): the SQLite file under the spend reader, `spend-record.sqlite3`.

The record keeps what a spend read learned about each transcript, so a restarted console opens only
the files that changed and holds no message id in memory. It is not the event log (ADR-console-049's
"never logged" holds) and it is derived: every row can be rebuilt by a cold read.

One `SpendRecord` is either `:memory:` (`path` None) or a file created 0600, in WAL mode with a
`busy_timeout` and `check_same_thread=False`. Tables:

- `meta`: the price stamp and `since`, the window start the record was last pruned to.
- `files`: one row per file, keyed by path: inode, size, `mtime_ns` and the offset of its last
  complete line. A file's `file_id` is stable while its row lives and is never given to another file.
- `keys`: interned `Key`s. `parts`: one row per (message id, file), WITHOUT ROWID, primary key
  (id, file_id): the read sequence number, the day, the key, the model and the six usage counts
  (input, cache write, cache read, output, 1-hour and 5-minute cache writes). `totals`: the `Tokens`
  per key, a cache derived from the parts.
- `pings`, `names`, `repos`, `labels` and `phases`: what a snapshot needs from files that are not
  opened. `names` holds the name a file gave a session with the read sequence number of the line (the
  latest by sequence wins), `labels` the journal label of each agent of a run, `phases` the top-level
  phases of a run, `pings` each ping (ts, conversation) with its day, model and usage. Each but `repos`
  (the repository of a session, found once per session ever) is tagged with its file and goes with it.

Opening checks `PRAGMA user_version`, the caller's stamp (the price table's), `PRAGMA quick_check` and
that every key row decodes. Any refusal, or damage found while checking (`is_damage`: `SQLITE_CORRUPT`,
`SQLITE_NOTADB`, a missing table, or a `RecordDamaged` for rows that disagree with each other), closes the
file, deletes it and its `-wal`/`-shm` and opens an empty record with `fresh` True. Any other error is
not damage and the file is kept: a lock held by another process (`SQLITE_BUSY`/`SQLITE_LOCKED`, once
`busy_ms` has passed), a passing `SQLITE_CANTOPEN`, `SQLITE_IOERR` or `SQLITE_FULL`, or a programming
error are raised for the caller to handle, as an `OSError` (an unwritable folder) is.

Size: about 400,000 parts at about 80 bytes each is about 32 MB (the ids about 11 MB of it), and
33,000 file rows add about 3 MB. Lookup per line: `lookup_parts` runs one `SELECT ... WHERE id IN (...)`
per 500 ids against the primary-key B-tree, O(log n): three or four mostly cached pages, about 2 to
5 microseconds per id. `parts` has no index on file or day, so `delete_file` and `prune` scan it
(about 0.2 s), which a replaced file or the first read of a UTC day pays.
"""

from __future__ import annotations

import json
import os
import sqlite3
import weakref
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from agent_tools.console import spend

SCHEMA_VERSION = 2
BATCH = 500
BUSY_MS = 5000
_BUSY_CODES = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
_DAMAGE_CODES = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)

_SCHEMA = """
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE files (file_id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL UNIQUE, inode INTEGER NOT NULL,
  size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, offset INTEGER NOT NULL);
CREATE TABLE keys (key_id INTEGER PRIMARY KEY, day TEXT NOT NULL, key TEXT NOT NULL UNIQUE);
CREATE TABLE parts (id TEXT NOT NULL, file_id INTEGER NOT NULL, seq INTEGER NOT NULL,
  day TEXT NOT NULL, key_id INTEGER NOT NULL, model TEXT,
  input INTEGER NOT NULL, cache_write INTEGER NOT NULL, cache_read INTEGER NOT NULL,
  output INTEGER NOT NULL, write_1h INTEGER NOT NULL, write_5m INTEGER NOT NULL,
  PRIMARY KEY (id, file_id)) WITHOUT ROWID;
CREATE TABLE totals (key_id INTEGER PRIMARY KEY, input INTEGER NOT NULL, cache_write INTEGER NOT NULL,
  cache_read INTEGER NOT NULL, output INTEGER NOT NULL, dollars REAL NOT NULL,
  approximate INTEGER NOT NULL);
CREATE TABLE pings (ts TEXT NOT NULL, conversation TEXT NOT NULL, file_id INTEGER NOT NULL,
  day TEXT NOT NULL, model TEXT,
  input INTEGER NOT NULL, cache_write INTEGER NOT NULL, cache_read INTEGER NOT NULL,
  output INTEGER NOT NULL, write_1h INTEGER NOT NULL, write_5m INTEGER NOT NULL,
  PRIMARY KEY (ts, conversation)) WITHOUT ROWID;
CREATE INDEX pings_file ON pings (file_id);
CREATE TABLE names (session TEXT NOT NULL, file_id INTEGER NOT NULL, seq INTEGER NOT NULL,
  name TEXT NOT NULL, PRIMARY KEY (session, file_id)) WITHOUT ROWID;
CREATE TABLE repos (session TEXT PRIMARY KEY, repo TEXT) WITHOUT ROWID;
CREATE TABLE labels (session TEXT NOT NULL, run TEXT NOT NULL, agent_id TEXT NOT NULL,
  file_id INTEGER NOT NULL, label TEXT NOT NULL, PRIMARY KEY (session, run, agent_id)) WITHOUT ROWID;
CREATE INDEX labels_file ON labels (file_id);
CREATE TABLE phases (session TEXT NOT NULL, run TEXT NOT NULL, phase TEXT NOT NULL,
  file_id INTEGER NOT NULL, PRIMARY KEY (session, run, phase)) WITHOUT ROWID;
CREATE INDEX phases_file ON phases (file_id);
"""
_USAGE = "input, cache_write, cache_read, output, write_1h, write_5m"
_PART_COLUMNS = f"id, file_id, seq, day, key_id, model, {_USAGE}"


class FileRow(NamedTuple):
    file_id: int
    path: str
    inode: int
    size: int
    mtime_ns: int
    offset: int


class Part(NamedTuple):
    """One message id as one file wrote it: `usage` is (input, cache write, cache read, output,
    1-hour cache write, 5-minute cache write)."""

    id: str
    file_id: int
    seq: int
    day: str
    key: spend.Key
    model: str | None
    usage: tuple[int, int, int, int, int, int]


def discard(path: Path) -> None:
    """Delete a record file with its `-wal` and `-shm`."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


class RecordDamaged(sqlite3.DatabaseError):
    """Rows of the record that disagree with each other (a key row that does not decode, a part or total
    naming a key row that is absent): damage SQLite itself does not report."""


def _code(error: Exception) -> int:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF


def is_lock(error: Exception) -> bool:
    """True when `error` is another process holding the record locked, which is not damage."""
    return _code(error) in _BUSY_CODES


def is_damage(error: Exception) -> bool:
    """True when `error` says the record file is damaged, so deleting it and reading cold is the repair.
    A passing error (no file handle, an I/O error, a full disk) or a bug is not damage."""
    return isinstance(error, RecordDamaged) or (
        isinstance(error, sqlite3.DatabaseError) and _code(error) in _DAMAGE_CODES)


class SpendRecord:
    def __init__(self, path: Path | None, stamp: str, *, busy_ms: int = BUSY_MS):
        self._stamp, self._busy_ms = stamp, busy_ms
        self._key_ids: dict[spend.Key, int] = {}
        self._keys: dict[int, spend.Key] = {}
        if path is None:
            self._db, self.fresh = self._create(":memory:"), True
            self._closer = weakref.finalize(self, self._db.close)
            return
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = self._reopen(path) if path.exists() and path.stat().st_size else None
        self.fresh = self._db is None
        if self._db is None:
            discard(path)
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            self._db = self._create(path)
        self._closer = weakref.finalize(self, self._db.close)

    def _connect(self, target: Path | str) -> sqlite3.Connection:
        db = sqlite3.connect(target, check_same_thread=False, timeout=self._busy_ms / 1000)
        try:
            db.execute(f"PRAGMA busy_timeout = {int(self._busy_ms)}")
            db.execute("PRAGMA journal_mode = WAL")
        except BaseException:
            db.close()
            raise
        return db

    def _create(self, target: Path | str) -> sqlite3.Connection:
        db = self._connect(target)
        try:
            db.executescript(_SCHEMA)
            db.execute("INSERT INTO meta VALUES ('stamp', ?)", (self._stamp,))
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.commit()
        except BaseException:
            db.close()
            raise
        return db

    def _reopen(self, path: Path) -> sqlite3.Connection | None:
        """The connection to a trusted record, None when the file is refused (and closed)."""
        db = None
        try:
            db = self._connect(path)
            stamp = db.execute("SELECT value FROM meta WHERE name = 'stamp'").fetchone()
            if (db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
                    and stamp == (self._stamp,)
                    and db.execute("PRAGMA quick_check").fetchall() == [("ok",)]):
                self._db = db
                self._load_keys()
                return db
        except sqlite3.DatabaseError as error:
            # A file with no `meta` table is not a record (SQLITE_ERROR): refused like damage.
            if not (is_damage(error) or _code(error) == sqlite3.SQLITE_ERROR):
                if db is not None:
                    db.close()
                raise
        self._key_ids.clear()
        self._keys.clear()
        if db is not None:
            db.close()
        return None

    def _load_keys(self) -> None:
        for key_id, text in self._db.execute("SELECT key_id, key FROM keys"):
            key = _decode_key(text)
            self._key_ids[key], self._keys[key_id] = key_id, key

    def _key(self, key_id: int) -> spend.Key:
        try:
            return self._keys[key_id]
        except KeyError:
            raise RecordDamaged(f"no key row {key_id}") from None

    def _intern(self, key: spend.Key) -> int:
        key_id = self._key_ids.get(key)
        if key_id is None:
            text = json.dumps(key, separators=(",", ":"))
            self._db.execute("INSERT OR IGNORE INTO keys (day, key) VALUES (?, ?)", (key.day, text))
            key_id = self._db.execute("SELECT key_id FROM keys WHERE key = ?", (text,)).fetchone()[0]
            self._key_ids[key], self._keys[key_id] = key_id, key
        return key_id

    def commit(self) -> None:
        self._db.commit()

    def close(self) -> None:
        """Close the connection, now or, for a record nobody closed, when it is collected."""
        self._closer()

    def files(self) -> dict[str, FileRow]:
        rows = self._db.execute("SELECT file_id, path, inode, size, mtime_ns, offset FROM files")
        return {row[1]: FileRow(*row) for row in rows}

    def put_file(self, path: str, inode: int, size: int, mtime_ns: int, offset: int) -> int:
        """Write the row of `path` (a new one, or the same `file_id` updated); its `file_id`."""
        self._db.execute(
            "INSERT INTO files (path, inode, size, mtime_ns, offset) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (path) DO UPDATE SET inode = excluded.inode, size = excluded.size, "
            "mtime_ns = excluded.mtime_ns, offset = excluded.offset",
            (path, inode, size, mtime_ns, offset))
        return self._db.execute("SELECT file_id FROM files WHERE path = ?", (path,)).fetchone()[0]

    def forget_file(self, path: str) -> None:
        """Drop the row of a file that is no longer listed, as the reader drops its cursor, with the names,
        journal labels and phases it gave: a cold read would not know them. Its parts and pings stay (they
        count until their day leaves the window), under a `file_id` no other file gets."""
        row = self._db.execute("SELECT file_id FROM files WHERE path = ?", (path,)).fetchone()
        if row is None:
            return
        for table in ("names", "labels", "phases", "files"):
            self._db.execute(f"DELETE FROM {table} WHERE file_id = ?", (row[0],))

    def lookup_parts(self, ids: Iterable[str]) -> dict[str, list[Part]]:
        """The stored parts of each message id among `ids` (an id with none is absent)."""
        wanted = list(dict.fromkeys(ids))
        found: dict[str, list[Part]] = {}
        for start in range(0, len(wanted), BATCH):
            batch = wanted[start:start + BATCH]
            marks = ",".join("?" * len(batch))
            for row in self._db.execute(
                    f"SELECT {_PART_COLUMNS} FROM parts WHERE id IN ({marks})", batch):
                found.setdefault(row[0], []).append(Part(
                    row[0], row[1], row[2], row[3], self._key(row[4]), row[5], tuple(row[6:])))
        return found

    def upsert_parts(self, parts: Iterable[Part]) -> None:
        self._db.executemany(
            f"INSERT OR REPLACE INTO parts ({_PART_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(p.id, p.file_id, p.seq, p.day, self._intern(p.key), p.model, *p.usage) for p in parts])

    def max_seq(self) -> int:
        """The largest read sequence number of any stored part or name (0 with none), where a restart
        resumes."""
        return self._db.execute(
            "SELECT MAX(COALESCE((SELECT MAX(seq) FROM parts), 0), "
            "COALESCE((SELECT MAX(seq) FROM names), 0))").fetchone()[0]

    def put_names(self, rows: Iterable[tuple[str, int, int, str]]) -> None:
        """Write (session, file_id, seq, name) rows; a file's later name for a session replaces its earlier."""
        self._db.executemany("INSERT OR REPLACE INTO names VALUES (?, ?, ?, ?)", list(rows))

    def load_names(self) -> dict[str, str]:
        """The name of each session: the one with the largest sequence number."""
        return dict(self._db.execute("SELECT session, name FROM names ORDER BY seq"))

    def put_repos(self, rows: Iterable[tuple[str, str | None]]) -> None:
        self._db.executemany("INSERT OR IGNORE INTO repos VALUES (?, ?)", list(rows))

    def load_repos(self) -> dict[str, str | None]:
        return dict(self._db.execute("SELECT session, repo FROM repos"))

    def put_labels(self, file_id: int, run: tuple[str, str], labels: Mapping[str, str],
                   phases: Iterable[str]) -> None:
        """Write the labels of the agents of a run and the top-level phases its journal showed."""
        session, name = run
        self._db.executemany("INSERT OR REPLACE INTO labels VALUES (?, ?, ?, ?, ?)",
                             [(session, name, agent, file_id, label) for agent, label in labels.items()])
        self._db.executemany("INSERT OR IGNORE INTO phases VALUES (?, ?, ?, ?)",
                             [(session, name, phase, file_id) for phase in phases])

    def load_labels(self) -> tuple[dict[tuple[str, str], dict[str, str]], dict[tuple[str, str], set[str]]]:
        """(the labels of each run by agent, the top-level phases of each run)."""
        labels: dict[tuple[str, str], dict[str, str]] = {}
        phases: dict[tuple[str, str], set[str]] = {}
        for session, run, agent, label in self._db.execute(
                "SELECT session, run, agent_id, label FROM labels"):
            labels.setdefault((session, run), {})[agent] = label
        for session, run, phase in self._db.execute("SELECT session, run, phase FROM phases"):
            phases.setdefault((session, run), set()).add(phase)
        return labels, phases

    def put_pings(self, file_id: int, pings: Iterable[tuple[str, str, str, str | None, tuple[int, ...]]]) -> None:
        """Write (ts, conversation, day, model, usage) pings; one already stored is kept."""
        self._db.executemany(
            f"INSERT OR IGNORE INTO pings (ts, conversation, file_id, day, model, {_USAGE}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(ts, conversation, file_id, day, model, *usage)
             for ts, conversation, day, model, usage in pings])

    def load_pings(self) -> dict[tuple[str, str], str]:
        """The day of each stored ping, by (ts, conversation)."""
        return {(ts, conversation): day for ts, conversation, day in
                self._db.execute("SELECT ts, conversation, day FROM pings")}

    def load_totals(self) -> dict[spend.Key, spend.Tokens]:
        rows = self._db.execute(
            "SELECT key_id, input, cache_write, cache_read, output, dollars, approximate FROM totals")
        return {self._key(row[0]): spend.Tokens(*row[1:6], bool(row[6])) for row in rows}

    def save_totals(self, totals: Mapping[spend.Key, spend.Tokens]) -> None:
        rows = [(self._intern(key), t.input, t.cache_write, t.cache_read, t.output, t.dollars,
                 int(t.approximate)) for key, t in totals.items()]
        self._db.execute("DELETE FROM totals")
        self._db.executemany("INSERT INTO totals VALUES (?, ?, ?, ?, ?, ?, ?)", rows)

    def file_parts(self, path: str) -> list[Part]:
        """The parts the file at `path` wrote (a scan of `parts`, as `delete_file` does)."""
        row = self._db.execute("SELECT file_id FROM files WHERE path = ?", (path,)).fetchone()
        if row is None:
            return []
        return [Part(r[0], r[1], r[2], r[3], self._key(r[4]), r[5], tuple(r[6:])) for r in self._db.execute(
            f"SELECT {_PART_COLUMNS} FROM parts WHERE file_id = ?", (row[0],))]

    def file_pings(self, path: str) -> list[tuple[str, str, str, str | None, tuple[int, ...]]]:
        """The (ts, conversation, day, model, usage) pings the file at `path` wrote."""
        return [(r[0], r[1], r[2], r[3], tuple(r[4:])) for r in self._db.execute(
            f"SELECT ts, conversation, day, model, {_USAGE} FROM pings WHERE file_id = "
            "(SELECT file_id FROM files WHERE path = ?)", (path,))]

    def uses_key(self, key: spend.Key) -> bool:
        """True when some part is counted under `key` (a scan of `parts`)."""
        key_id = self._key_ids.get(key)
        return key_id is not None and self._db.execute(
            "SELECT 1 FROM parts WHERE key_id = ? LIMIT 1", (key_id,)).fetchone() is not None

    def has_ping_day(self, day: str) -> bool:
        """True when some ping is dated `day`."""
        return self._db.execute("SELECT 1 FROM pings WHERE day = ? LIMIT 1", (day,)).fetchone() is not None

    def delete_file(self, path: str) -> list[str]:
        """Delete the row of `path` with its parts, pings, names and labels; the message ids of the
        parts removed, for the caller to recompute their totals."""
        row = self._db.execute("SELECT file_id FROM files WHERE path = ?", (path,)).fetchone()
        if row is None:
            return []
        file_id = row[0]
        ids = [found[0] for found in
               self._db.execute("SELECT id FROM parts WHERE file_id = ?", (file_id,))]
        for table in ("parts", "pings", "names", "labels", "phases", "files"):
            self._db.execute(f"DELETE FROM {table} WHERE file_id = ?", (file_id,))
        return ids

    def pruned_to(self) -> str | None:
        """The window start the record was last pruned to; None before its first prune."""
        row = self._db.execute("SELECT value FROM meta WHERE name = 'since'").fetchone()
        return row[0] if row else None

    def straddling(self, since: str) -> dict[str, list[Part]]:
        """The parts of each message id that has one dated before `since` and one on or after it."""
        ids = [found[0] for found in self._db.execute(
            "SELECT DISTINCT id FROM parts WHERE day < ? "
            "AND id IN (SELECT id FROM parts WHERE day >= ?)", (since, since))]
        return self.lookup_parts(ids)

    def prune(self, since: str) -> None:
        """Delete the parts and pings dated before `since` (a `YYYY-MM-DD` date) and the totals of
        the keys of those days, and keep `since` as the window start pruned to."""
        self._db.execute("DELETE FROM parts WHERE day < ?", (since,))
        self._db.execute("DELETE FROM pings WHERE day < ?", (since,))
        self._db.execute(
            "DELETE FROM totals WHERE key_id IN (SELECT key_id FROM keys WHERE day < ?)", (since,))
        self._db.execute("INSERT OR REPLACE INTO meta VALUES ('since', ?)", (since,))


def _decode_key(text: str) -> spend.Key:
    try:
        day, session, run, agent, source = json.loads(text)
        return spend.Key(day, session, tuple(run) if run is not None else None, agent, source)
    except (ValueError, TypeError) as error:
        raise RecordDamaged(f"a key row that does not decode: {error}") from None
